#include "RenderAdapter.h"
#include "DatasetExporter.h"
#include "Components/SceneCaptureComponent2D.h"
#include "Components/StaticMeshComponent.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/SceneCapture2D.h"
#include "Engine/TextureRenderTarget2D.h"
#include "Engine/World.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Materials/MaterialInterface.h"
#include "Misc/Paths.h"
#include "RenderingThread.h"
#include "UObject/StrongObjectPtr.h"
#include "Misc/CommandLine.h"
#include "Misc/Parse.h"
#include "HAL/IConsoleManager.h"
#include "GameFramework/Actor.h"
#include "RenderUtils.h"
#include "RHI.h"
#include "RHIGPUReadback.h"
#include "Async/Async.h"
#include "Misc/FileHelper.h"
#include "HAL/FileManager.h"
#include "Math/Float16Color.h"
#include <atomic>

namespace
{
	FLinearColor LabelColor(int32 Id)
	{
		return FLinearColor((Id & 255)/255.0f, ((Id >> 8) & 255)/255.0f, 0, 1);
	}

	bool ReadLabel(const FLinearColor& Pixel, int32& Id)
	{
		const int32 Low=FMath::RoundToInt(Pixel.R*255.0f), High=FMath::RoundToInt(Pixel.G*255.0f);
		Id=Low+256*High;
		return Low>=0 && Low<=255 && High>=0 && High<=255
			&& FMath::Abs(Pixel.R*255.0f-Low)<0.1f && FMath::Abs(Pixel.G*255.0f-High)<0.1f && FMath::Abs(Pixel.B)<0.0001f;
	}

}

struct FBastionAsyncWriteState
{
    std::atomic<int32> Pending{0}, Failed{0};
};
struct FBastionAsyncPlane
{
    FRHIGPUTextureReadback Readback{TEXT("BastionAsyncPlane")};
    int32 Width=0, Height=0;
    bool Label=false;
};
struct FBastionSensorCapture
{
    TWeakObjectPtr<ASceneCapture2D> Light, Label;
    TStrongObjectPtr<UTextureRenderTarget2D> LightTarget, LabelTarget;
};
struct FBastionAsyncFrame
{
    bool Sensor=false;
    TArray<TSharedPtr<FBastionAsyncPlane, ESPMode::ThreadSafe>> Planes; // sensor mode only, in the order of the metadata
    FRHIGPUTextureReadback Rgb{TEXT("BastionAsyncRgb")}, Mask{TEXT("BastionAsyncMask")}, Auxiliary{TEXT("BastionAsyncAux")};
    FString Metadata, Destination;
    int32 Width=0, Height=0;
};
struct FBastionRenderSession
{
	TWeakObjectPtr<ASceneCapture2D> Actor;
	TWeakObjectPtr<ADirectionalLight> Light;
	TWeakObjectPtr<ADirectionalLight> Moon;
	TArray<TWeakObjectPtr<ADirectionalLight>> EarthLights;
	TWeakObjectPtr<AActor> Atmosphere;
	TStrongObjectPtr<UMaterialInterface> Label;
	TArray<TPair<UStaticMeshComponent*,TArray<UMaterialInterface*>>> Originals;
	bool Good = true;
	int32 SettleTicks = 2;
	bool RgbCaptured = false;
	TWeakObjectPtr<ASceneCapture2D> MaskActor;
	TWeakObjectPtr<ASceneCapture2D> HdrActor;
	TMap<int32, FBastionSensorCapture> SensorCaptures; // by samples per side
	TWeakObjectPtr<ASceneCapture2D> BackgroundActor;
	TWeakObjectPtr<ASceneCapture2D> UnoccludedActor;
	TStrongObjectPtr<UTextureRenderTarget2D> PersistentUnoccluded;
	TStrongObjectPtr<UTextureRenderTarget2D> PersistentBackground;
	TStrongObjectPtr<UTextureRenderTarget2D> PersistentHdr;
	TStrongObjectPtr<UTextureRenderTarget2D> PersistentRgb, PersistentMask;
	TArray<TPair<UStaticMeshComponent*, UStaticMeshComponent*>> LabelCopies;
	int32 LiveFrame = INDEX_NONE, ReadbackWait = 0, StartupRetries = 0;
    TArray<TSharedPtr<FBastionAsyncFrame, ESPMode::ThreadSafe>> AsyncFrames;
    TSharedPtr<FBastionAsyncWriteState, ESPMode::ThreadSafe> AsyncWrites=MakeShared<FBastionAsyncWriteState, ESPMode::ThreadSafe>();
	~FBastionRenderSession()
	{
		for (const auto& Original : Originals) if (IsValid(Original.Key))
			for (int32 Slot = 0; Slot < Original.Value.Num(); ++Slot) Original.Key->SetMaterial(Slot, Original.Value[Slot]);
		if (Actor.IsValid()) Actor->Destroy();
		if (Light.IsValid()) Light->Destroy();
		if (Moon.IsValid()) Moon->Destroy();
		for (auto EarthLight : EarthLights) if (EarthLight.IsValid()) EarthLight->Destroy();
		if (Atmosphere.IsValid()) Atmosphere->Destroy();
		if (MaskActor.IsValid()) MaskActor->Destroy();
		if (HdrActor.IsValid()) HdrActor->Destroy();
		for (auto& Item : SensorCaptures) for (auto& Capture : {Item.Value.Light, Item.Value.Label}) if (Capture.IsValid()) Capture->Destroy();
		if (BackgroundActor.IsValid()) BackgroundActor->Destroy();
		if (UnoccludedActor.IsValid()) UnoccludedActor->Destroy();
		for (const auto& Copy : LabelCopies) if (IsValid(Copy.Value)) Copy.Value->GetOwner()->Destroy();
	}
};

bool BastionRender::PollAsync(FBastionRun& Run, bool& Idle)
{
    Idle=true;
    if (!Run.RenderSession) return true;
    auto& S=*Run.RenderSession;
    if (S.AsyncWrites->Failed.load()) return false;
    while (S.AsyncFrames.Num())
    {
        if(S.AsyncWrites->Pending.load()>=Run.AsyncCapacity)break;
        auto Frame=S.AsyncFrames[0];
        if (Frame->Sensor)
        {
            bool Ready=true; int64 Total=0;
            for (const auto& Plane:Frame->Planes) { Ready&=Plane->Readback.IsReady(); Total+=int64(Plane->Width)*Plane->Height*(Plane->Label?2:8); }
            if (!Ready) break;
            FTCHARToUTF8 Text(*Frame->Metadata); const uint32 Size=Text.Length();
            auto Data=MakeShared<TArray<uint8>,ESPMode::ThreadSafe>(); Data->Reserve(4+Size+Total);
            Data->Append(reinterpret_cast<const uint8*>(&Size),4); Data->Append(reinterpret_cast<const uint8*>(Text.Get()),Size);
            for (const auto& Plane:Frame->Planes)
            {
                int32 Pitch=0, Height=0; const auto* Pixel=static_cast<const FFloat16Color*>(Plane->Readback.Lock(Pitch,&Height));
                if (!Pixel || Pitch<Plane->Width || Height<Plane->Height) return false;
                if (!Plane->Label) for (int32 Y=0;Y<Plane->Height;++Y) Data->Append(reinterpret_cast<const uint8*>(Pixel+Y*Pitch),Plane->Width*8);
                else for (int32 Y=0;Y<Plane->Height;++Y) for (int32 X=0;X<Plane->Width;++X)
                {
                    const auto& P=Pixel[Y*Pitch+X]; int32 Label=0;
                    if (!ReadLabel(FLinearColor(P.R.GetFloat(),P.G.GetFloat(),P.B.GetFloat(),P.A.GetFloat()),Label)) { Plane->Readback.Unlock(); return false; }
                    const uint16 Value=uint16(Label); Data->Append(reinterpret_cast<const uint8*>(&Value),2);
                }
                Plane->Readback.Unlock();
            }
            auto State=S.AsyncWrites; State->Pending.fetch_add(1); FString Path=Frame->Destination;
            Async(EAsyncExecution::ThreadPool,[State,Data,Path]()
            {
                const bool Ok=FFileHelper::SaveArrayToFile(*Data,*(Path+TEXT(".tmp")))
                    && IFileManager::Get().Move(*Path,*(Path+TEXT(".tmp")),false,true);
                if (!Ok) State->Failed.fetch_add(1);
                State->Pending.fetch_sub(1);
            });
            S.AsyncFrames.RemoveAt(0);
            continue;
        }
        if (!Frame->Rgb.IsReady() || !Frame->Mask.IsReady() || !Frame->Auxiliary.IsReady()) break;
        FTCHARToUTF8 Json(*Frame->Metadata);
        const uint32 Length=Json.Length(); const int32 Pixels=Frame->Width*Frame->Height;
        auto Bytes=MakeShared<TArray<uint8>,ESPMode::ThreadSafe>();
        Bytes->Reserve(4+Length+Pixels*8); Bytes->Append(reinterpret_cast<const uint8*>(&Length),4);
        Bytes->Append(reinterpret_cast<const uint8*>(Json.Get()),Length);
        int32 Pitch=0, Height=0; const auto* Rgb=static_cast<const FColor*>(Frame->Rgb.Lock(Pitch,&Height));
        if (!Rgb || Pitch<Frame->Width || Height<Frame->Height) return false;
        for (int32 Y=0;Y<Frame->Height;++Y) Bytes->Append(reinterpret_cast<const uint8*>(Rgb+Y*Pitch),Frame->Width*4);
        Frame->Rgb.Unlock();
        for (auto* Readback:{&Frame->Mask,&Frame->Auxiliary})
        {
            const auto* Mask=static_cast<const FFloat16Color*>(Readback->Lock(Pitch,&Height));
            if (!Mask || Pitch<Frame->Width || Height<Frame->Height) return false;
            for (int32 Y=0;Y<Frame->Height;++Y) for (int32 X=0;X<Frame->Width;++X)
            {
                const auto& P=Mask[Y*Pitch+X]; int32 Label=0;
                if (!ReadLabel(FLinearColor(P.R.GetFloat(),P.G.GetFloat(),P.B.GetFloat(),P.A.GetFloat()),Label))
                { Readback->Unlock(); return false; }
                const uint16 Value=uint16(Label); Bytes->Append(reinterpret_cast<const uint8*>(&Value),2);
            }
            Readback->Unlock();
        }
        auto State=S.AsyncWrites; State->Pending.fetch_add(1); FString Path=Frame->Destination;
        Async(EAsyncExecution::ThreadPool,[State,Bytes,Path]()
        {
            const bool Ok=FFileHelper::SaveArrayToFile(*Bytes,*(Path+TEXT(".tmp")))
                && IFileManager::Get().Move(*Path,*(Path+TEXT(".tmp")),false,true);
            if (!Ok) State->Failed.fetch_add(1);
            State->Pending.fetch_sub(1);
        });
        S.AsyncFrames.RemoveAt(0);
    }
    Idle=S.AsyncFrames.IsEmpty() && S.AsyncWrites->Pending.load()==0;
    return S.AsyncWrites->Failed.load()==0;
}

void BastionRender::AsyncQueueCounts(const FBastionRun& Run,int32& Readbacks,int32& Writes)
{
    Readbacks=Run.RenderSession?Run.RenderSession->AsyncFrames.Num():0;
    Writes=Run.RenderSession?Run.RenderSession->AsyncWrites->Pending.load():0;
}

BastionRender::EResult BastionRender::CaptureStep(UWorld* World, FBastionRun& Run)
{
	auto Fail = [&](const FString& Message) { Run.Errors.Add({TEXT("capture_failed"), Run.Output, Message}); Run.RenderSession.Reset(); return EResult::Failed; };
	if (!Run.RenderSession)
	{
		UMaterialInterface* Label = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Runtime/M_InstanceLabel.M_InstanceLabel"));
		if (!Label) return Fail(TEXT("Cooked instance-label material missing"));
		ASceneCapture2D* Actor = World->SpawnActor<ASceneCapture2D>();
		if (!Actor) return Fail(TEXT("Cannot create capture actor"));
		Run.RenderSession = MakeShared<FBastionRenderSession>();
		auto& Session = *Run.RenderSession; Session.Actor = Actor; Session.Label.Reset(Label);
		auto* Capture = Actor->GetCaptureComponent2D();
		Actor->SetActorTransform(Run.Scenario.Camera);
		Capture->FOVAngle = Run.Scenario.HorizontalFov;
		Capture->bCaptureEveryFrame = false; Capture->bCaptureOnMovement = false;
		Capture->bAlwaysPersistRenderingState = true;
		Capture->ShowFlags.SetAntiAliasing(false);
		Capture->ShowFlags.SetTemporalAA(false);
		Capture->ShowFlags.SetMotionBlur(false);
		// Opt-in visual comparison: keep the established M2X preset reproducible.
		const bool LightingPreview = FParse::Param(FCommandLine::Get(), TEXT("BastionRgbLightingPreview"));
		if (LightingPreview)
		{
			if (auto* AA = IConsoleManager::Get().FindConsoleVariable(TEXT("r.AntiAliasingMethod"))) AA->Set(1, ECVF_SetByCode);
			if (auto* RT = IConsoleManager::Get().FindConsoleVariable(TEXT("r.Lumen.HardwareRayTracing"))) RT->Set(1, ECVF_SetByCode);
			Capture->ShowFlags.SetAntiAliasing(true); // FXAA: no temporal history contamination between samples.
			Capture->bAlwaysPersistRenderingState = true;
			Capture->PostProcessSettings.bOverride_DynamicGlobalIlluminationMethod = true;
			Capture->PostProcessSettings.DynamicGlobalIlluminationMethod = EDynamicGlobalIlluminationMethod::Lumen;
			Capture->PostProcessSettings.bOverride_ReflectionMethod = true;
			Capture->PostProcessSettings.ReflectionMethod = EReflectionMethod::Lumen;
			Capture->PostProcessSettings.bOverride_LumenSceneLightingQuality = true;
			Capture->PostProcessSettings.LumenSceneLightingQuality = 2;
		}
		Run.Manifest->SetStringField(TEXT("rgb_lighting_profile"), LightingPreview ? TEXT("lumen-hardware-if-supported-shadows-fxaa-preview") : TEXT("m2x-baseline"));
		// Run the fixed MANUAL exposure pass; no automatic luminance adaptation.
		Capture->ShowFlags.SetEyeAdaptation(true);
		// Fixed configured display compensation; not calibrated sensor radiometry.
		Capture->PostProcessSettings.bOverride_AutoExposureMethod = true;
		Capture->PostProcessSettings.AutoExposureMethod = AEM_Manual;
		Capture->PostProcessSettings.bOverride_AutoExposureApplyPhysicalCameraExposure = true;
		Capture->PostProcessSettings.AutoExposureApplyPhysicalCameraExposure = false;
		Capture->PostProcessSettings.bOverride_AutoExposureBias = true;
		Capture->PostProcessSettings.AutoExposureBias = Run.Scenario.ExposureBias;
		Capture->ShowFlags.SetAtmosphere(Run.Scenario.AtmosphereEnabled);
		Capture->ShowFlags.SetFog(false);
		Capture->PrimitiveRenderMode = ESceneCapturePrimitiveRenderMode::PRM_UseShowOnlyList;
		for (auto& Object : Run.Loaded) for (auto* Mesh : Object.Meshes) Capture->ShowOnlyComponent(Mesh);
		ADirectionalLight* Light = World->SpawnActor<ADirectionalLight>();
		if (!Light) return Fail(TEXT("Cannot create capture light"));
		Session.Light = Light;
		Light->GetLightComponent()->SetMobility(EComponentMobility::Movable);
		Light->SetActorRotation(FRotator(Run.Scenario.LightRotationDeg.X,Run.Scenario.LightRotationDeg.Y,Run.Scenario.LightRotationDeg.Z));
		Light->GetLightComponent()->SetIntensity(Run.Scenario.SunIntensity);
		Light->GetLightComponent()->SetCastShadows(LightingPreview);
		if (Run.Scenario.MoonIntensity > 0)
		{
			auto* Moon = World->SpawnActor<ADirectionalLight>();
			if (!Moon) return Fail(TEXT("Cannot create lunar reflected-light approximation"));
			Session.Moon = Moon;
			Moon->GetLightComponent()->SetMobility(EComponentMobility::Movable);
			Moon->SetActorRotation(FRotator(Run.Scenario.MoonRotationDeg.X,Run.Scenario.MoonRotationDeg.Y,Run.Scenario.MoonRotationDeg.Z));
			Moon->GetLightComponent()->SetIntensity(Run.Scenario.MoonIntensity);
			Moon->GetLightComponent()->SetCastShadows(LightingPreview);
		}
		if (Run.Scenario.AtmosphereEnabled)
		{
			auto* Atmosphere = World->SpawnActor<AActor>();
			if (!Atmosphere) return Fail(TEXT("Cannot create atmospheric actor"));
			Session.Atmosphere = Atmosphere;
			auto* Sky = NewObject<USkyAtmosphereComponent>(Atmosphere);
			Atmosphere->AddInstanceComponent(Sky); Atmosphere->SetRootComponent(Sky);
			Sky->TransformMode = ESkyAtmosphereTransformMode::PlanetCenterAtComponentTransform;
			Sky->BottomRadius = Run.Scenario.AtmosphereRadiusKm;
			Sky->AtmosphereHeight = 60;
			Sky->RegisterComponentWithWorld(World);
			Atmosphere->SetActorLocation(Run.Scenario.AtmosphereCenterM*100.0);
			auto* SunComponent = Cast<UDirectionalLightComponent>(Light->GetLightComponent());
			SunComponent->SetAtmosphereSunLight(true); SunComponent->SetAtmosphereSunLightIndex(0);
			SunComponent->bPerPixelAtmosphereTransmittance = true;
		}
		// Rotation/intensity changes reach render proxies at the end of the tick.
		// Freeze input, then wait before RGB just as we do before the mask pass.
		return EResult::Pending;
	}
	auto& Session = *Run.RenderSession;
	if (--Session.SettleTicks > 0) return EResult::Pending;
	if (!Session.Actor.IsValid()) return Fail(TEXT("Capture actor lost during settling"));
	auto* Actor = Session.Actor.Get();
	auto* Capture = Actor->GetCaptureComponent2D();
	if (!Session.RgbCaptured)
	{
		if (!Session.Label.IsValid()) return Fail(TEXT("Label material lost before RGB capture"));
		UTextureRenderTarget2D* Target = NewObject<UTextureRenderTarget2D>(Actor);
		Target->ClearColor = FLinearColor::Black;
		Target->RenderTargetFormat = ETextureRenderTargetFormat::RTF_RGBA8;
		Target->InitAutoFormat(Run.Scenario.Width, Run.Scenario.Height);
		Target->UpdateResourceImmediate(true);
		Capture->TextureTarget = Target;
		Capture->CaptureSource = ESceneCaptureSource::SCS_FinalColorLDR;
		Capture->CaptureScene(); FlushRenderingCommands();
		TArray<FColor> Rgb;
		FReadSurfaceDataFlags Flags(RCM_UNorm); Flags.SetLinearToGamma(false);
		bool Good = Target->GameThread_GetRenderTargetResource()->ReadPixels(Rgb, Flags);
		for (auto& Pixel : Rgb) Pixel.A = 255;
		Good &= BastionExport::SavePng(FPaths::Combine(Run.Output,TEXT("rgb_000000.png")), Run.Scenario.Width, Run.Scenario.Height, Rgb);
		for (auto& Object : Run.Loaded) for (auto* Mesh : Object.Meshes)
		{
			Session.Originals.Emplace(Mesh, Mesh->GetMaterials());
			auto* Material = UMaterialInstanceDynamic::Create(Session.Label.Get(), Mesh);
			Material->SetVectorParameterValue(TEXT("InstanceColor"), LabelColor(Object.InstanceId));
			for (int32 Slot = 0; Slot < Mesh->GetNumMaterials(); ++Slot) Mesh->SetMaterial(Slot, Material);
		}
		Session.Good = Good;
		Session.RgbCaptured = true; Session.SettleTicks = 2;
		// Same-frame proxy replacement produced an empty capture in Shipping.
		// Yield through engine ticks with the scene and camera still frozen.
		return EResult::Pending;
	}
	bool Good = Session.Good;
	FReadSurfaceDataFlags Flags(RCM_MinMax); Flags.SetLinearToGamma(false);
	UTextureRenderTarget2D* MaskTarget = NewObject<UTextureRenderTarget2D>(Actor);
	MaskTarget->ClearColor = FLinearColor::Black;
	MaskTarget->RenderTargetFormat = ETextureRenderTargetFormat::RTF_RGBA16f;
	MaskTarget->InitAutoFormat(Run.Scenario.Width, Run.Scenario.Height);
	MaskTarget->UpdateResourceImmediate(true);
	Capture->TextureTarget = MaskTarget;
	Capture->CaptureSource = ESceneCaptureSource::SCS_SceneColorHDR;
	Capture->ShowFlags.SetAntiAliasing(false);
	Capture->ShowFlags.SetTemporalAA(false);
	Capture->ShowFlags.SetPostProcessing(false);
	Capture->ShowFlags.SetEyeAdaptation(false);
	Capture->ShowFlags.SetTonemapper(false);
	Capture->ShowFlags.SetBloom(false);
	Capture->ShowFlags.SetAtmosphere(false);
	Capture->ShowFlags.SetLighting(true);
	Capture->CaptureScene(); FlushRenderingCommands();
	TArray<FLinearColor> Linear;
	Good &= MaskTarget->GameThread_GetRenderTargetResource()->ReadLinearColorPixels(Linear, Flags);
	TArray<FColor> Mask;
	TMap<int32,int32> Counts;
	TSet<int32> ValidIds; ValidIds.Add(0);
	for (const auto& Object : Run.Loaded) { ValidIds.Add(Object.InstanceId); Counts.Add(Object.InstanceId, 0); }
	bool PaletteValid = true;
	for (const auto& Pixel : Linear)
	{
		int32 Id=0;
		PaletteValid &= ReadLabel(Pixel,Id) && ValidIds.Contains(Id);
		Counts.FindOrAdd(Id)++;
		Mask.Add(FColor(uint8(Id & 255),uint8((Id >> 8) & 255),0,255));
	}
	Good &= PaletteValid;
	Good &= BastionExport::SavePng(FPaths::Combine(Run.Output,TEXT("instance_000000.png")), Run.Scenario.Width, Run.Scenario.Height, Mask);
	auto Histogram = MakeShared<FJsonObject>();
	for (auto Count : Counts) Histogram->SetNumberField(FString::FromInt(Count.Key), Count.Value);
	Run.Manifest->SetObjectField(TEXT("visible_pixel_counts"), Histogram);
	const bool WideLabels=Run.Scenario.Objects.ContainsByPredicate([](const FBastionObject& Object){return Object.InstanceId>255;});
	Run.Manifest->SetStringField(TEXT("mask_encoding"), WideLabels ? TEXT("PNG RGB uint8; instance_id=R+256*G, B=0; background=0; no AA") : TEXT("PNG RGB uint8; R=instance_id, G=B=0; background=0; no AA"));
	Run.Manifest->SetBoolField(TEXT("mask_palette_exact"), PaletteValid);
	Run.Manifest->SetStringField(TEXT("rgb"), TEXT("rgb_000000.png"));
	Run.Manifest->SetStringField(TEXT("instance_mask"), TEXT("instance_000000.png"));
	if (!Good) return Fail(TEXT("Readback, exact label palette, or PNG output failed"));
	Run.RenderSession.Reset();
	return EResult::Succeeded;
}

// Sensor mode: draw only bodies that are wide enough to have a shape. No tone curve, no exposure, no anti-aliasing filter.
static bool CaptureSensor(UWorld* World, FBastionRun& Run, FBastionRenderSession& S)
{
    auto Frame=MakeShared<FBastionAsyncFrame,ESPMode::ThreadSafe>();
    Frame->Sensor=true; Frame->Metadata=Run.AsyncMetadata; Frame->Width=Run.Scenario.Width; Frame->Height=Run.Scenario.Height;
    Frame->Destination=FPaths::Combine(Run.AsyncRoot,TEXT("spool"),FString::Printf(TEXT("%09d.pkt"),Run.FrameIndex));
    auto Read=[&](UTextureRenderTarget2D* Target,bool Label)
    {
        auto Plane=MakeShared<FBastionAsyncPlane,ESPMode::ThreadSafe>();
        Plane->Width=Target->SizeX; Plane->Height=Target->SizeY; Plane->Label=Label; Frame->Planes.Add(Plane);
        // A new target gets its texture on the render thread, so it is looked up there and not here.
        auto* Resource=Target->GameThread_GetRenderTargetResource();
        ENQUEUE_RENDER_COMMAND(BastionSensorCopy)([Plane,Resource](FRHICommandListImmediate& Cmd){ Plane->Readback.EnqueueCopy(Cmd,Resource->GetRenderTargetTexture()); });
    };
    auto Shown=[&](const FBastionLoadedObject& Object){ return Object.SceneField!=Run.HiddenSceneField && !Run.SensorHidden.Contains(Object.SceneField); };
    auto* Hdr=S.HdrActor->GetCaptureComponent2D();
    if (Run.SensorBodies)
    {
        Hdr->ShowOnlyComponents.Reset();
        for (const auto& Object:Run.Loaded) if (Object.InstanceId==0 && Shown(Object) && !Run.SensorObservers.Contains(Object.SceneField)) for (auto* Mesh:Object.Meshes) Hdr->ShowOnlyComponent(Mesh);
        Hdr->CaptureScene(); Read(S.PersistentHdr.Get(),false);
    }
    for (const auto& Tile:Run.SensorTiles)
    {
        auto& C=S.SensorCaptures.FindOrAdd(Tile.Samples);
        if (!C.Light.IsValid())
        {
            auto Make=[&](TWeakObjectPtr<ASceneCapture2D>& Actor,TStrongObjectPtr<UTextureRenderTarget2D>& Target,USceneCaptureComponent2D* Like)
            {
                Actor=World->SpawnActor<ASceneCapture2D>(); if (!Actor.IsValid()) return false;
                auto* T=NewObject<UTextureRenderTarget2D>(Actor.Get()); T->ClearColor=FLinearColor::Black; T->RenderTargetFormat=RTF_RGBA16f;
                T->InitAutoFormat(Tile.Samples,Tile.Samples); T->UpdateResourceImmediate(true); Target.Reset(T);
                auto* K=Actor->GetCaptureComponent2D(); K->bCaptureEveryFrame=false; K->bCaptureOnMovement=false; K->bAlwaysPersistRenderingState=true;
                K->PrimitiveRenderMode=ESceneCapturePrimitiveRenderMode::PRM_UseShowOnlyList; K->CaptureSource=ESceneCaptureSource::SCS_SceneColorHDR;
                K->ShowFlags=Like->ShowFlags; K->PostProcessSettings=Like->PostProcessSettings; K->bUseRayTracingIfEnabled=Like->bUseRayTracingIfEnabled;
                K->bUseCustomProjectionMatrix=true; K->TextureTarget=T; return true;
            };
            if (!Make(C.Light,C.LightTarget,Hdr) || !Make(C.Label,C.LabelTarget,S.MaskActor->GetCaptureComponent2D())) return false;
        }
        // Off-axis view: the tile covers pixels [X0, X0+Size) x [Y0, Y0+Size) of the full image, so sample and pixel edges line up.
        const double W=Run.Scenario.Width, H=Run.Scenario.Height, Size=Tile.Size, Focal=1/FMath::Tan(FMath::DegreesToRadians(double(Run.Scenario.HorizontalFov))/2);
        FMatrix Projection(ForceInitToZero);
        Projection.M[0][0]=Focal*W/Size; Projection.M[1][1]=Focal*W/Size;
        Projection.M[2][0]=(W-2*Tile.X0)/Size-1; Projection.M[2][1]=1-(H-2*Tile.Y0)/Size;
        Projection.M[2][3]=1; Projection.M[3][2]=GNearClippingPlane;
        for (auto* Actor:{C.Light.Get(),C.Label.Get()})
        {
            Actor->SetActorTransform(Run.Scenario.Camera); auto* K=Actor->GetCaptureComponent2D();
            K->FOVAngle=Run.Scenario.HorizontalFov; K->CustomProjectionMatrix=Projection; K->ShowOnlyComponents.Reset();
        }
        auto* Light=C.Light->GetCaptureComponent2D(); auto* Label=C.Label->GetCaptureComponent2D();
        Light->ShowFlags.SetAtmosphere(Run.Scenario.AtmosphereEnabled); Light->PostProcessSettings.AutoExposureBias=Run.Scenario.ExposureBias;
        for (const auto& Object:Run.Loaded) if (Shown(Object)) for (auto* Mesh:Object.Meshes)
        {
            Light->ShowOnlyComponent(Mesh);
            for (const auto& Copy:S.LabelCopies) if (Copy.Key==Mesh) Label->ShowOnlyComponent(Copy.Value);
        }
        Light->CaptureScene(); Read(C.LightTarget.Get(),false);
        Label->CaptureScene(); Read(C.LabelTarget.Get(),true);
    }
    S.AsyncFrames.Add(Frame);
    return true;
}

BastionRender::EResult BastionRender::CapturePersistent(UWorld* World, FBastionRun& Run)
{
	auto Fail = [&](const FString& Message) { Run.Errors.Add({TEXT("live_capture_failed"), Run.Output, Message}); return EResult::Failed; };
	if (!Run.RenderSession)
	{
		Run.RenderSession = MakeShared<FBastionRenderSession>();
		auto& S = *Run.RenderSession;
		S.Label.Reset(LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Runtime/M_InstanceLabel.M_InstanceLabel")));
		if (!S.Label.IsValid()) return Fail(TEXT("Instance label material missing"));
		S.Actor = World->SpawnActor<ASceneCapture2D>();
		S.MaskActor = World->SpawnActor<ASceneCapture2D>();
		S.Light = World->SpawnActor<ADirectionalLight>();
		S.Moon = World->SpawnActor<ADirectionalLight>();
		if (!S.Actor.IsValid() || !S.MaskActor.IsValid() || !S.Light.IsValid() || !S.Moon.IsValid()) return Fail(TEXT("Persistent scene allocation failed"));
		auto* Rgb = S.Actor->GetCaptureComponent2D();
		auto* Mask = S.MaskActor->GetCaptureComponent2D();
		const bool TargetShadows = Run.Scenario.TargetShadowMode!=TEXT("none");
		const bool RayShadows = Run.Scenario.TargetShadowMode==TEXT("raytraced_sun");
		if (RayShadows && (!IsRayTracingEnabled() || !GRHISupportsRayTracing || (!GRHISupportsRayTracingShaders && !GRHISupportsInlineRayTracing))) return Fail(TEXT("Requested ray-traced Sun shadows are unavailable on the active RHI"));
		Rgb->bUseRayTracingIfEnabled = RayShadows;
		if (TargetShadows)
		{
			if (auto* Virtual = IConsoleManager::Get().FindConsoleVariable(TEXT("r.Shadow.Virtual.Enable"))) Virtual->Set(0, ECVF_SetByCode);
			if (auto* Quality = IConsoleManager::Get().FindConsoleVariable(TEXT("r.ShadowQuality"))) Quality->Set(5, ECVF_SetByCode);
			if (auto* Captures = IConsoleManager::Get().FindConsoleVariable(TEXT("r.RayTracing.SceneCaptures"))) Captures->Set(-1, ECVF_SetByCode);
			if (auto* Directional = IConsoleManager::Get().FindConsoleVariable(TEXT("r.RayTracing.Shadows.Lights.Directional"))) Directional->Set(1, ECVF_SetByCode);
		}
		Rgb->ShowFlags.SetDynamicShadows(TargetShadows);
		for (auto* Capture : {Rgb, Mask})
		{
			Capture->bCaptureEveryFrame = false; Capture->bCaptureOnMovement = false;
			Capture->bAlwaysPersistRenderingState = true;
			Capture->PrimitiveRenderMode = ESceneCapturePrimitiveRenderMode::PRM_UseShowOnlyList;
			Capture->ShowFlags.SetTemporalAA(false); Capture->ShowFlags.SetMotionBlur(false);
		}
		if (auto* AA = IConsoleManager::Get().FindConsoleVariable(TEXT("r.AntiAliasingMethod"))) AA->Set(1, ECVF_SetByCode);
		Rgb->ShowFlags.SetAntiAliasing(true);
		Rgb->ShowFlags.SetFog(false);
		Rgb->PostProcessSettings.bOverride_AutoExposureMethod = true;
		Rgb->PostProcessSettings.AutoExposureMethod = AEM_Manual;
		Rgb->PostProcessSettings.bOverride_AutoExposureApplyPhysicalCameraExposure = true;
		Rgb->PostProcessSettings.AutoExposureApplyPhysicalCameraExposure = false;
		Rgb->PostProcessSettings.bOverride_AutoExposureBias = true;
		Rgb->PostProcessSettings.bOverride_FilmToe = true;
		// Keep the accepted direct-light display profile; failed Lumen preview stays separate.
		Rgb->PostProcessSettings.bOverride_DynamicGlobalIlluminationMethod = true;
		Rgb->PostProcessSettings.DynamicGlobalIlluminationMethod = EDynamicGlobalIlluminationMethod::None;
		Rgb->PostProcessSettings.bOverride_ReflectionMethod = true;
		Rgb->PostProcessSettings.ReflectionMethod = EReflectionMethod::None;
		Mask->ShowFlags.SetAntiAliasing(false); Mask->ShowFlags.SetPostProcessing(false);
		Mask->ShowFlags.SetEyeAdaptation(false); Mask->ShowFlags.SetTonemapper(false);
		Mask->ShowFlags.SetBloom(false); Mask->ShowFlags.SetAtmosphere(false); Mask->ShowFlags.SetFog(false);
		// Snapshot time and camera can jump between captures. Historical GPU
		// occlusion results can suppress a newly returned target for one frame.
		// Depth testing within this capture still handles physical occlusion.
		Rgb->ShowFlags.SetDisableOcclusionQueries(true);
		Mask->ShowFlags.SetDisableOcclusionQueries(true);
		for (auto& Object : Run.Loaded) for (auto* Source : Object.Meshes)
		{
			// Channel 1 is camera-local finite-disk Earth radiance, targets only.
			// Never illuminate the Earth with its own reflected-light samples.
			Source->SetLightingChannels(true, Object.InstanceId>0, false);
			Source->SetCastShadow(TargetShadows && Object.InstanceId>0);
			Source->SetVisibleInRayTracing(RayShadows && Object.InstanceId>0);
			Rgb->ShowOnlyComponent(Source);
			auto* Owner = World->SpawnActor<AActor>();
			auto* Copy = NewObject<UStaticMeshComponent>(Owner);
			Owner->SetRootComponent(Copy); Owner->AddInstanceComponent(Copy);
			Copy->SetStaticMesh(Source->GetStaticMesh()); Copy->SetMobility(EComponentMobility::Movable);
			Copy->SetCollisionEnabled(ECollisionEnabled::NoCollision); Copy->SetCastShadow(false);
			Copy->SetVisibleInSceneCaptureOnly(true);
			Copy->SetVisibleInRayTracing(false);
			auto* Label = UMaterialInstanceDynamic::Create(S.Label.Get(), Copy);
			const int32* Observer=Run.SensorObservers.Find(Object.SceneField); // empty unless sensor mode is on
			Label->SetVectorParameterValue(TEXT("InstanceColor"), LabelColor(Observer ? *Observer : Object.InstanceId));
			for (int32 Slot = 0; Slot < Source->GetNumMaterials(); ++Slot) Copy->SetMaterial(Slot, Label);
			Copy->RegisterComponent(); Copy->SetWorldTransform(Source->GetComponentTransform());
			S.LabelCopies.Emplace(Source, Copy); Mask->ShowOnlyComponent(Copy);
		}
		for (auto* Light : {S.Light.Get(), S.Moon.Get()})
		{
			Light->GetLightComponent()->SetMobility(EComponentMobility::Movable);
			Light->GetLightComponent()->SetCastShadows(false);
		}
		auto* ShadowSun = Cast<UDirectionalLightComponent>(S.Light->GetLightComponent());
		ShadowSun->SetCastShadows(TargetShadows);
		ShadowSun->SetCastRaytracedShadows(RayShadows ? ECastRayTracedShadow::Enabled : ECastRayTracedShadow::Disabled);
		ShadowSun->SetDynamicShadowDistanceMovableLight(TargetShadows && !RayShadows ? 10000.f : 0.f);
		ShadowSun->SetDynamicShadowCascades(TargetShadows && !RayShadows ? 2 : 0);
		ShadowSun->ContactShadowLength = 0;
		Run.Manifest->SetStringField(TEXT("target_shadow_mode"), Run.Scenario.TargetShadowMode);
		Run.Manifest->SetBoolField(TEXT("ray_tracing_enabled"), IsRayTracingEnabled());
		Run.Manifest->SetStringField(TEXT("rhi_name"), GDynamicRHI ? GDynamicRHI->GetName() : TEXT("unavailable"));
		Run.Manifest->SetBoolField(TEXT("rhi_ray_tracing_supported"), GRHISupportsRayTracing);
		Run.Manifest->SetBoolField(TEXT("rhi_ray_tracing_shaders"), GRHISupportsRayTracingShaders);
		Run.Manifest->SetBoolField(TEXT("rhi_inline_ray_tracing"), GRHISupportsInlineRayTracing);
		Run.Manifest->SetNumberField(TEXT("sun_ray_traced_shadow_enum"), int32(ShadowSun->GetCastRaytracedShadow()));
		Run.Manifest->SetNumberField(TEXT("sun_shadow_distance_cm"), TargetShadows && !RayShadows ? 10000 : 0);
		Run.Manifest->SetNumberField(TEXT("contact_shadow_length"), ShadowSun->ContactShadowLength);
		Run.Manifest->SetBoolField(TEXT("rgb_capture_ray_tracing"), Rgb->bUseRayTracingIfEnabled);
		Run.Manifest->SetBoolField(TEXT("earthshine_shadows"), false);
		Run.Manifest->SetNumberField(TEXT("sun_shadow_cascades"), TargetShadows && !RayShadows ? 2 : 0);
		for (const auto& Sample : Run.Scenario.EarthLights)
		{
			auto* Light=World->SpawnActor<ADirectionalLight>();
			if (!Light) return Fail(TEXT("Earthshine light allocation failed"));
			Light->GetLightComponent()->SetMobility(EComponentMobility::Movable);
			Light->GetLightComponent()->SetCastShadows(false);
			Light->GetLightComponent()->SetLightingChannels(false,true,false);
			S.EarthLights.Add(Light);
		}
		if (Run.Scenario.AtmosphereEnabled)
		{
			auto* Actor = World->SpawnActor<AActor>(); S.Atmosphere = Actor;
			auto* Sky = NewObject<USkyAtmosphereComponent>(Actor);
			Actor->AddInstanceComponent(Sky); Actor->SetRootComponent(Sky);
			Sky->TransformMode = ESkyAtmosphereTransformMode::PlanetCenterAtComponentTransform;
			Sky->BottomRadius = Run.Scenario.AtmosphereRadiusKm; Sky->AtmosphereHeight = 60;
			Sky->RegisterComponentWithWorld(World);
			auto* SunComponent = Cast<UDirectionalLightComponent>(S.Light->GetLightComponent());
			SunComponent->SetAtmosphereSunLight(true);
			SunComponent->SetAtmosphereSunLightIndex(0);
			SunComponent->bPerPixelAtmosphereTransmittance = true;
		}
		auto Target = [&](ETextureRenderTargetFormat Format)
		{
			auto* T = NewObject<UTextureRenderTarget2D>(S.Actor.Get());
			T->ClearColor = FLinearColor::Black; T->RenderTargetFormat = Format;
			T->InitAutoFormat(Run.Scenario.Width, Run.Scenario.Height); T->UpdateResourceImmediate(true);
			return T;
		};
		S.PersistentRgb.Reset(Target(ETextureRenderTargetFormat::RTF_RGBA8));
		S.PersistentMask.Reset(Target(ETextureRenderTargetFormat::RTF_RGBA16f));
		Rgb->TextureTarget = S.PersistentRgb.Get(); Rgb->CaptureSource = ESceneCaptureSource::SCS_FinalColorLDR;
		Mask->TextureTarget = S.PersistentMask.Get(); Mask->CaptureSource = ESceneCaptureSource::SCS_SceneColorHDR;
		bool UnoccludedMask=false;
		Run.Scenario.Definition->TryGetBoolField(TEXT("unoccluded_mask_capture"),UnoccludedMask);
		if (UnoccludedMask)
		{
			S.UnoccludedActor=World->SpawnActor<ASceneCapture2D>();
			if (!S.UnoccludedActor.IsValid()) return Fail(TEXT("Target-only mask allocation failed"));
			auto* U=S.UnoccludedActor->GetCaptureComponent2D();
			U->bCaptureEveryFrame=false; U->bCaptureOnMovement=false; U->bAlwaysPersistRenderingState=true;
			U->PrimitiveRenderMode=ESceneCapturePrimitiveRenderMode::PRM_UseShowOnlyList;
			U->ShowFlags=Mask->ShowFlags; U->CaptureSource=Mask->CaptureSource;
			for (const auto& Object : Run.Loaded) if (Object.InstanceId>0) for (auto* Source : Object.Meshes)
				for (const auto& Copy : S.LabelCopies) if (Copy.Key==Source) U->ShowOnlyComponent(Copy.Value);
			S.PersistentUnoccluded.Reset(Target(ETextureRenderTargetFormat::RTF_RGBA16f)); U->TextureTarget=S.PersistentUnoccluded.Get();
		}
		bool BackgroundReference=false;
		Run.Scenario.Definition->TryGetBoolField(TEXT("background_reference_capture"),BackgroundReference);
		if (BackgroundReference)
		{
			S.BackgroundActor=World->SpawnActor<ASceneCapture2D>();
			if (!S.BackgroundActor.IsValid()) return Fail(TEXT("Background reference allocation failed"));
			auto* Bg=S.BackgroundActor->GetCaptureComponent2D();
			Bg->bCaptureEveryFrame=false; Bg->bCaptureOnMovement=false; Bg->bAlwaysPersistRenderingState=true;
			Bg->PrimitiveRenderMode=ESceneCapturePrimitiveRenderMode::PRM_UseShowOnlyList;
			Bg->ShowFlags=Rgb->ShowFlags; Bg->PostProcessSettings=Rgb->PostProcessSettings;
			Bg->CaptureSource=Rgb->CaptureSource; Bg->bUseRayTracingIfEnabled=Rgb->bUseRayTracingIfEnabled;
			for (auto& Object : Run.Loaded) if (Object.InstanceId==0) for (auto* Source : Object.Meshes) Bg->ShowOnlyComponent(Source);
			S.PersistentBackground.Reset(Target(ETextureRenderTargetFormat::RTF_RGBA8));
			Bg->TextureTarget=S.PersistentBackground.Get();
		}
		if (Run.Scenario.DiagnosticLinearHdr || Run.SensorMode)
		{
			S.HdrActor=World->SpawnActor<ASceneCapture2D>();
			if (!S.HdrActor.IsValid()) return Fail(TEXT("Diagnostic HDR capture allocation failed"));
			auto* Hdr=S.HdrActor->GetCaptureComponent2D();
			Hdr->bCaptureEveryFrame=false; Hdr->bCaptureOnMovement=false; Hdr->bAlwaysPersistRenderingState=true;
			Hdr->bUseRayTracingIfEnabled=Rgb->bUseRayTracingIfEnabled;
			Hdr->PrimitiveRenderMode=ESceneCapturePrimitiveRenderMode::PRM_UseShowOnlyList;
			Hdr->ShowFlags=Rgb->ShowFlags;
			Hdr->ShowFlags.SetAntiAliasing(false); Hdr->ShowFlags.SetPostProcessing(false);
			Hdr->PostProcessSettings=Rgb->PostProcessSettings;
			for (auto& Object : Run.Loaded) for (auto* Source : Object.Meshes) Hdr->ShowOnlyComponent(Source);
			S.PersistentHdr.Reset(Target(ETextureRenderTargetFormat::RTF_RGBA16f));
			Hdr->TextureTarget=S.PersistentHdr.Get(); Hdr->CaptureSource=ESceneCaptureSource::SCS_SceneColorHDR;
		}
		return EResult::Pending;
	}
	auto& S = *Run.RenderSession;
	if (S.LiveFrame != Run.FrameIndex)
	{
		S.LiveFrame = Run.FrameIndex;
		S.Actor->SetActorTransform(Run.Scenario.Camera); S.MaskActor->SetActorTransform(Run.Scenario.Camera);
		if (S.UnoccludedActor.IsValid())
		{
			S.UnoccludedActor->SetActorTransform(Run.Scenario.Camera);
			S.UnoccludedActor->GetCaptureComponent2D()->FOVAngle=Run.Scenario.HorizontalFov;
		}
		if (S.HdrActor.IsValid())
		{
			S.HdrActor->SetActorTransform(Run.Scenario.Camera);
			auto* Hdr=S.HdrActor->GetCaptureComponent2D(); Hdr->FOVAngle=Run.Scenario.HorizontalFov;
			Hdr->PostProcessSettings.AutoExposureBias=Run.Scenario.ExposureBias;
			Hdr->PostProcessSettings.FilmToe=Run.Scenario.FilmToe;
			Hdr->ShowFlags.SetAtmosphere(Run.Scenario.AtmosphereEnabled);
		}
		for (const auto& Copy : S.LabelCopies)
		{
			if (!IsValid(Copy.Key) || !IsValid(Copy.Value)) return Fail(TEXT("Persistent geometry was lost"));
			Copy.Value->SetWorldTransform(Copy.Key->GetComponentTransform());
		}
		for (auto* C : {S.Actor->GetCaptureComponent2D(), S.MaskActor->GetCaptureComponent2D()}) C->FOVAngle = Run.Scenario.HorizontalFov;
		S.Actor->GetCaptureComponent2D()->PostProcessSettings.AutoExposureBias = Run.Scenario.ExposureBias;
		S.Actor->GetCaptureComponent2D()->PostProcessSettings.FilmToe = Run.Scenario.FilmToe;
		if (S.EarthLights.Num()!=Run.Scenario.EarthLights.Num()) return Fail(TEXT("Earthshine topology changed"));
		for (int32 I=0; I<S.EarthLights.Num(); ++I)
		{
			const auto& Sample=Run.Scenario.EarthLights[I]; auto* Light=S.EarthLights[I].Get();
			if (!Light) return Fail(TEXT("Earthshine light was lost"));
			Light->SetActorRotation(FRotator(Sample.RotationDeg.X,Sample.RotationDeg.Y,Sample.RotationDeg.Z));
			Light->GetLightComponent()->SetIntensity(Sample.Intensity);
		}
		S.Actor->GetCaptureComponent2D()->ShowFlags.SetAtmosphere(Run.Scenario.AtmosphereEnabled);
		S.Light->SetActorRotation(FRotator(Run.Scenario.LightRotationDeg.X, Run.Scenario.LightRotationDeg.Y, Run.Scenario.LightRotationDeg.Z));
		S.Light->GetLightComponent()->SetIntensity(Run.Scenario.SunIntensity);
		S.Moon->SetActorRotation(FRotator(Run.Scenario.MoonRotationDeg.X, Run.Scenario.MoonRotationDeg.Y, Run.Scenario.MoonRotationDeg.Z));
		S.Moon->GetLightComponent()->SetIntensity(Run.Scenario.MoonIntensity);
		if (S.Atmosphere.IsValid()) S.Atmosphere->SetActorLocation(Run.Scenario.AtmosphereCenterM * 100.0);
		if (S.BackgroundActor.IsValid())
		{
			S.BackgroundActor->SetActorTransform(Run.Scenario.Camera);
			auto* Bg=S.BackgroundActor->GetCaptureComponent2D();
			Bg->FOVAngle=Run.Scenario.HorizontalFov;
			Bg->PostProcessSettings=S.Actor->GetCaptureComponent2D()->PostProcessSettings;
			Bg->ShowFlags=S.Actor->GetCaptureComponent2D()->ShowFlags;
		}
		S.ReadbackWait = 2; S.RgbCaptured = false;
		if (!Run.AsyncCapture) return EResult::Pending;
	}
	if (Run.AsyncCapture)
	{
        if (!S.UnoccludedActor.IsValid())return Fail(TEXT("Auxiliary mask actor unavailable"));
        if(S.AsyncFrames.Num()>=Run.AsyncCapacity || S.AsyncWrites->Pending.load()>=Run.AsyncCapacity)
            return EResult::Pending;
        if (Run.SensorMode) return CaptureSensor(World,Run,S) ? EResult::Succeeded : Fail(TEXT("Sensor capture allocation failed"));
        auto* Rgb=S.Actor->GetCaptureComponent2D(); auto* Mask=S.MaskActor->GetCaptureComponent2D();
        Rgb->ShowOnlyComponents.Reset(); Mask->ShowOnlyComponents.Reset();
        for (const auto& Object:Run.Loaded) if (Object.SceneField!=Run.HiddenSceneField) for (auto* Mesh:Object.Meshes)
        {
            Rgb->ShowOnlyComponent(Mesh);
            for (const auto& Copy:S.LabelCopies) if (Copy.Key==Mesh) Mask->ShowOnlyComponent(Copy.Value);
        }
        Rgb->CaptureScene(); Mask->CaptureScene(); S.UnoccludedActor->GetCaptureComponent2D()->CaptureScene();
        auto Frame=MakeShared<FBastionAsyncFrame,ESPMode::ThreadSafe>();
        Frame->Metadata=Run.AsyncMetadata; Frame->Width=Run.Scenario.Width; Frame->Height=Run.Scenario.Height;
        Frame->Destination=FPaths::Combine(Run.AsyncRoot,TEXT("spool"),FString::Printf(TEXT("%09d.pkt"),Run.FrameIndex));
        S.AsyncFrames.Add(Frame);
        FTextureRHIRef R=S.PersistentRgb->GetRenderTargetResource()->GetRenderTargetTexture();
        FTextureRHIRef M=S.PersistentMask->GetRenderTargetResource()->GetRenderTargetTexture();
        FTextureRHIRef A=S.PersistentUnoccluded->GetRenderTargetResource()->GetRenderTargetTexture();
        ENQUEUE_RENDER_COMMAND(BastionAsyncCopies)([Frame,R,M,A](FRHICommandListImmediate& Cmd)
        { Frame->Rgb.EnqueueCopy(Cmd,R); Frame->Mask.EnqueueCopy(Cmd,M); Frame->Auxiliary.EnqueueCopy(Cmd,A); });
        return EResult::Succeeded;
	}
	if (--S.ReadbackWait > 0) return EResult::Pending;
	if (!S.RgbCaptured)
	{
		S.Actor->GetCaptureComponent2D()->CaptureScene();
		S.MaskActor->GetCaptureComponent2D()->CaptureScene();
		if (S.BackgroundActor.IsValid()) S.BackgroundActor->GetCaptureComponent2D()->CaptureScene();
		if (S.UnoccludedActor.IsValid()) S.UnoccludedActor->GetCaptureComponent2D()->CaptureScene();
		if (S.HdrActor.IsValid()) S.HdrActor->GetCaptureComponent2D()->CaptureScene();
		FlushRenderingCommands();
		S.RgbCaptured = true; S.ReadbackWait = 2;
		return EResult::Pending;
	}
	TArray<FColor> Rgb; TArray<FLinearColor> Linear;
	FReadSurfaceDataFlags RgbFlags(RCM_UNorm); RgbFlags.SetLinearToGamma(false);
	FReadSurfaceDataFlags MaskFlags(RCM_MinMax); MaskFlags.SetLinearToGamma(false);
	if (!S.PersistentRgb->GameThread_GetRenderTargetResource()->ReadPixels(Rgb, RgbFlags)
		|| !S.PersistentMask->GameThread_GetRenderTargetResource()->ReadLinearColorPixels(Linear, MaskFlags)
		|| Rgb.Num() != Run.Scenario.Width * Run.Scenario.Height || Linear.Num() != Rgb.Num()) return Fail(TEXT("Persistent readback failed"));
	TSet<int32> ValidIds; ValidIds.Add(0); TMap<int32, int32> Counts;
	for (const auto& Object : Run.Loaded) { ValidIds.Add(Object.InstanceId); Counts.FindOrAdd(Object.InstanceId); }
	Counts.FindOrAdd(0);
	TArray<FColor> Mask; Mask.Reserve(Linear.Num()); int32 LitTargetPixels = 0;
	for (int32 I = 0; I < Linear.Num(); ++I)
	{
		int32 Id=0;
		if (!ReadLabel(Linear[I],Id) || !ValidIds.Contains(Id)) return Fail(TEXT("Persistent mask palette not exact"));
		Counts.FindOrAdd(Id)++; Mask.Add(FColor(uint8(Id & 255), uint8((Id >> 8) & 255), 0, 255)); Rgb[I].A = 255;
		if (Id > 0 && FMath::Max3(Rgb[I].R, Rgb[I].G, Rgb[I].B) > 4) LitTargetPixels++;
	}
	double Minimum = 0; Run.Scenario.Definition->TryGetNumberField(TEXT("startup_min_lit_target_pixels"), Minimum);
	if (Run.FrameIndex == 0 && LitTargetPixels < Minimum)
	{
		if (++S.StartupRetries > 120) return Fail(TEXT("Declared startup visibility never became ready; no empty frame published"));
		S.RgbCaptured = false; S.ReadbackWait = 2; return EResult::Pending;
	}
	if (!BastionExport::SavePng(FPaths::Combine(Run.Output, TEXT("rgb_000000.png")), Run.Scenario.Width, Run.Scenario.Height, Rgb)
		|| !BastionExport::SavePng(FPaths::Combine(Run.Output, TEXT("instance_000000.png")), Run.Scenario.Width, Run.Scenario.Height, Mask)) return Fail(TEXT("Persistent PNG write failed"));
	if (S.UnoccludedActor.IsValid())
	{
		TArray<FLinearColor> Pixels; TArray<FColor> Labels; TMap<int32,int32> UnoccludedCounts;
		if (!S.PersistentUnoccluded->GameThread_GetRenderTargetResource()->ReadLinearColorPixels(Pixels,MaskFlags) || Pixels.Num()!=Rgb.Num()) return Fail(TEXT("Target-only mask readback failed"));
		for (const auto& Pixel : Pixels)
		{
			int32 Id=0; if (!ReadLabel(Pixel,Id) || !ValidIds.Contains(Id)) return Fail(TEXT("Target-only mask palette not exact"));
			UnoccludedCounts.FindOrAdd(Id)++; Labels.Add(FColor(uint8(Id & 255),uint8((Id >> 8) & 255),0,255));
		}
		if (!BastionExport::SavePng(FPaths::Combine(Run.Output,TEXT("unoccluded_000000.png")),Run.Scenario.Width,Run.Scenario.Height,Labels)) return Fail(TEXT("Target-only mask write failed"));
		auto Histogram=MakeShared<FJsonObject>();
		for (auto Count : UnoccludedCounts) Histogram->SetNumberField(FString::FromInt(Count.Key),Count.Value);
		Run.Manifest->SetObjectField(TEXT("unoccluded_pixel_counts"),Histogram);
		Run.Manifest->SetStringField(TEXT("unoccluded_instance_mask"),TEXT("unoccluded_000000.png"));
		Run.Manifest->SetStringField(TEXT("unoccluded_mask_scope"),TEXT("Target geometry with known backgrounds excluded; target-target depth retained; used only to continue an already mask-triggered event"));
	}
	if (S.BackgroundActor.IsValid())
	{
		TArray<FColor> Background;
		if (!S.PersistentBackground->GameThread_GetRenderTargetResource()->ReadPixels(Background,RgbFlags)
			|| !BastionExport::SavePng(FPaths::Combine(Run.Output,TEXT("background_000000.png")),Run.Scenario.Width,Run.Scenario.Height,Background)) return Fail(TEXT("Background reference readback/write failed"));
		Run.Manifest->SetStringField(TEXT("background_reference"),TEXT("background_000000.png"));
		Run.Manifest->SetStringField(TEXT("background_reference_scope"),TEXT("Synthetic known-environment image; unknown meshes excluded; not target mask or deployable real-camera reference"));
	}
	if (S.HdrActor.IsValid())
	{
		TArray<FLinearColor> HdrPixels;
		if (!S.PersistentHdr->GameThread_GetRenderTargetResource()->ReadLinearColorPixels(HdrPixels,MaskFlags)
			|| !BastionExport::SavePfm(FPaths::Combine(Run.Output,TEXT("scene_linear_000000.pfm")),Run.Scenario.Width,Run.Scenario.Height,HdrPixels)) return Fail(TEXT("Diagnostic linear HDR readback/write failed"));
		Run.Manifest->SetStringField(TEXT("diagnostic_linear_hdr"),TEXT("scene_linear_000000.pfm"));
		Run.Manifest->SetStringField(TEXT("linear_hdr_encoding"),TEXT("PFM RGB float32 little endian bottom-to-top; RGBA16f SceneColor readback; relative engine scene values, not calibrated radiance"));
	}
	auto Histogram = MakeShared<FJsonObject>();
	for (const auto& Count : Counts) Histogram->SetNumberField(FString::FromInt(Count.Key), Count.Value);
	Run.Manifest->SetObjectField(TEXT("visible_pixel_counts"), Histogram);
	Run.Manifest->SetBoolField(TEXT("mask_palette_exact"), true);
	const bool WideLabels=Run.Scenario.Objects.ContainsByPredicate([](const FBastionObject& Object){return Object.InstanceId>255;});
	Run.Manifest->SetStringField(TEXT("mask_encoding"), WideLabels ? TEXT("PNG RGB uint8; instance_id=R+256*G, B=0; background=0; no AA") : TEXT("PNG RGB uint8; R=instance_id, G=B=0; background=0; no AA"));
	Run.Manifest->SetStringField(TEXT("rgb"), TEXT("rgb_000000.png"));
	Run.Manifest->SetStringField(TEXT("instance_mask"), TEXT("instance_000000.png"));
	Run.Manifest->SetStringField(TEXT("rgb_lighting_profile"), Run.Scenario.EarthLights.IsEmpty() ? TEXT("m2x-direct-light-fxaa-no-lumen") : TEXT("sun-moon-finite-disk-lambert-earthshine-fxaa-no-lumen"));
	Run.Manifest->SetNumberField(TEXT("earthshine_light_samples"), S.EarthLights.Num());
	Run.Manifest->SetStringField(TEXT("earthshine_receiver_policy"), TEXT("target-only lighting channel 1; no Earth/sky self-illumination"));
	Run.Manifest->SetNumberField(TEXT("film_toe"), Run.Scenario.FilmToe);
	Run.Manifest->SetNumberField(TEXT("startup_capture_retries"), S.StartupRetries);
	Run.Manifest->SetNumberField(TEXT("capture_actor_initializations"), 2 + int32(S.HdrActor.IsValid()) + int32(S.BackgroundActor.IsValid()) + int32(S.UnoccludedActor.IsValid()));
	Run.Manifest->SetNumberField(TEXT("render_target_initializations"), 2 + int32(S.HdrActor.IsValid()) + int32(S.BackgroundActor.IsValid()) + int32(S.UnoccludedActor.IsValid()));
	Run.Manifest->SetNumberField(TEXT("persistent_mesh_count"), S.LabelCopies.Num());
	Run.Manifest->SetBoolField(TEXT("pbr_materials_replaced_for_mask"), false);
	Run.Manifest->SetBoolField(TEXT("hardware_occlusion_queries_enabled"), false);
	Run.Manifest->SetNumberField(TEXT("rgb_capture_actor_id"), S.Actor->GetUniqueID());
	Run.Manifest->SetNumberField(TEXT("mask_capture_actor_id"), S.MaskActor->GetUniqueID());
	Run.Manifest->SetNumberField(TEXT("rgb_render_target_id"), S.PersistentRgb->GetUniqueID());
	Run.Manifest->SetNumberField(TEXT("mask_render_target_id"), S.PersistentMask->GetUniqueID());
	TArray<TSharedPtr<FJsonValue>> SceneActors;
	for (const auto& Object : Run.Loaded) for (auto* Mesh : Object.Meshes) SceneActors.Add(MakeShared<FJsonValueNumber>(Mesh->GetOwner()->GetUniqueID()));
	Run.Manifest->SetArrayField(TEXT("scene_actor_ids"), SceneActors);
	return EResult::Succeeded;
}

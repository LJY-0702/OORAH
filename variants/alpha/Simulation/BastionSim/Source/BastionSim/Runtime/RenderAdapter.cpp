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
#include "HAL/FileManager.h"
#include "Misc/Paths.h"
#include "RenderingThread.h"
#include "UObject/StrongObjectPtr.h"

struct FBastionRenderSession
{
	TWeakObjectPtr<ASceneCapture2D> Actor;
	TWeakObjectPtr<ADirectionalLight> Light;
	TWeakObjectPtr<ADirectionalLight> Moon;
	TWeakObjectPtr<AActor> Atmosphere;
	TStrongObjectPtr<UMaterialInterface> Label;
	TArray<TPair<UStaticMeshComponent*,TArray<UMaterialInterface*>>> Originals;
	TStrongObjectPtr<UTextureRenderTarget2D> RgbTarget, MaskTarget;
	TArray<TWeakObjectPtr<UStaticMeshComponent>> LabelMeshes;
	TArray<TStrongObjectPtr<UMaterialInstanceDynamic>> LabelMaterials;
	bool Good = true;
	int32 SettleTicks = 2;
	bool RgbCaptured = false;
	bool ContinuousInitialized = false;
	int32 ContinuousFrameIndex = INDEX_NONE;
	int32 ContinuousPhase = 0;
	~FBastionRenderSession()
	{
		for (const auto& Original : Originals) if (IsValid(Original.Key))
			for (int32 Slot = 0; Slot < Original.Value.Num(); ++Slot) Original.Key->SetMaterial(Slot, Original.Value[Slot]);
		if (Actor.IsValid()) Actor->Destroy();
		if (Light.IsValid()) Light->Destroy();
		if (Moon.IsValid()) Moon->Destroy();
		if (Atmosphere.IsValid()) Atmosphere->Destroy();
	}
};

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
		Light->GetLightComponent()->SetCastShadows(false);
		if (Run.Scenario.MoonIntensity > 0)
		{
			auto* Moon = World->SpawnActor<ADirectionalLight>();
			if (!Moon) return Fail(TEXT("Cannot create lunar reflected-light approximation"));
			Session.Moon = Moon;
			Moon->GetLightComponent()->SetMobility(EComponentMobility::Movable);
			Moon->SetActorRotation(FRotator(Run.Scenario.MoonRotationDeg.X,Run.Scenario.MoonRotationDeg.Y,Run.Scenario.MoonRotationDeg.Z));
			Moon->GetLightComponent()->SetIntensity(Run.Scenario.MoonIntensity);
			Moon->GetLightComponent()->SetCastShadows(false);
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
	if (Run.Continuous) return CaptureContinuousStep(World, Run);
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
			Material->SetVectorParameterValue(TEXT("InstanceColor"), FLinearColor(Object.InstanceId/255.0f,0,0,1));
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
		const int32 Id = FMath::RoundToInt(Pixel.R*255.0f);
		PaletteValid &= ValidIds.Contains(Id) && FMath::Abs(Pixel.R*255.0f-Id) < 0.1f && FMath::Abs(Pixel.G) < 0.0001f && FMath::Abs(Pixel.B) < 0.0001f;
		Counts.FindOrAdd(Id)++;
		Mask.Add(FColor(uint8(FMath::Clamp(Id,0,255)),0,0,255));
	}
	Good &= PaletteValid;
	Good &= BastionExport::SavePng(FPaths::Combine(Run.Output,TEXT("instance_000000.png")), Run.Scenario.Width, Run.Scenario.Height, Mask);
	auto Histogram = MakeShared<FJsonObject>();
	for (auto Count : Counts) Histogram->SetNumberField(FString::FromInt(Count.Key), Count.Value);
	Run.Manifest->SetObjectField(TEXT("visible_pixel_counts"), Histogram);
	Run.Manifest->SetStringField(TEXT("mask_encoding"), TEXT("PNG RGB uint8; R=instance_id, G=B=0; background=0; no AA"));
	Run.Manifest->SetBoolField(TEXT("mask_palette_exact"), PaletteValid);
	Run.Manifest->SetStringField(TEXT("rgb"), TEXT("rgb_000000.png"));
	Run.Manifest->SetStringField(TEXT("instance_mask"), TEXT("instance_000000.png"));
	if (!Good) return Fail(TEXT("Readback, exact label palette, or PNG output failed"));
	Run.RenderSession.Reset();
	return EResult::Succeeded;
}

BastionRender::EResult BastionRender::CaptureContinuousStep(UWorld* World, FBastionRun& Run)
{
	auto Fail = [&](const FString& Message)
	{
		Run.Errors.Add({TEXT("continuous_capture_failed"), Run.Output, Message});
		Run.RenderSession.Reset();
		return EResult::Failed;
	};
	if (!Run.RenderSession) return Fail(TEXT("Persistent render session was not initialized"));
	auto& Session = *Run.RenderSession;
	if (!Session.Actor.IsValid()) return Fail(TEXT("Persistent scene-capture actor was lost"));
	if (!Session.ContinuousInitialized)
	{
		auto* Actor = Session.Actor.Get();
		auto* Capture = Actor->GetCaptureComponent2D();
		Session.RgbTarget.Reset(NewObject<UTextureRenderTarget2D>(Actor));
		Session.RgbTarget->ClearColor = FLinearColor::Black;
		Session.RgbTarget->RenderTargetFormat = ETextureRenderTargetFormat::RTF_RGBA8;
		Session.RgbTarget->InitAutoFormat(Run.Scenario.Width, Run.Scenario.Height);
		Session.RgbTarget->UpdateResourceImmediate(true);
		Session.MaskTarget.Reset(NewObject<UTextureRenderTarget2D>(Actor));
		Session.MaskTarget->ClearColor = FLinearColor::Black;
		Session.MaskTarget->RenderTargetFormat = ETextureRenderTargetFormat::RTF_RGBA16f;
		Session.MaskTarget->InitAutoFormat(Run.Scenario.Width, Run.Scenario.Height);
		Session.MaskTarget->UpdateResourceImmediate(true);
		for (auto& Object : Run.Loaded) for (auto* Mesh : Object.Meshes)
		{
			if (!IsValid(Mesh)) return Fail(TEXT("A persistent target mesh was lost during initialization"));
			Session.LabelMeshes.Add(Mesh);
			Session.Originals.Emplace(Mesh, Mesh->GetMaterials());
			auto* LabelMaterial = UMaterialInstanceDynamic::Create(Session.Label.Get(), Mesh);
			if (!LabelMaterial) return Fail(TEXT("Cannot create persistent instance-label material"));
			LabelMaterial->SetVectorParameterValue(TEXT("InstanceColor"), FLinearColor(Object.InstanceId / 255.0f, 0, 0, 1));
			Session.LabelMaterials.Emplace(LabelMaterial);
		}
		Session.ContinuousInitialized = true;
		Session.ContinuousFrameIndex = INDEX_NONE;
		Session.ContinuousPhase = 0;
		Session.SettleTicks = 2;
		return EResult::Pending;
	}
	if (Session.ContinuousFrameIndex != Run.CompletedFrames)
	{
		Session.ContinuousFrameIndex = Run.CompletedFrames;
		Session.ContinuousPhase = 0;
		Session.SettleTicks = 2;
		Session.Actor->SetActorTransform(Run.Scenario.Camera);
		Session.Actor->GetCaptureComponent2D()->FOVAngle = Run.Scenario.HorizontalFov;
	}
	if (Session.SettleTicks > 0) { --Session.SettleTicks; return EResult::Pending; }
	const FString Folder = FPaths::Combine(Run.Output, TEXT("frames"), FString::Printf(TEXT("%06d"), Run.CompletedFrames));
	if (Session.ContinuousPhase == 0)
	{
		if (!IFileManager::Get().MakeDirectory(*Folder, true)) return Fail(TEXT("Cannot create frame output folder"));
		auto* Capture = Session.Actor->GetCaptureComponent2D();
		Capture->TextureTarget = Session.RgbTarget.Get();
		Capture->CaptureSource = ESceneCaptureSource::SCS_FinalColorLDR;
		Capture->ShowFlags.SetPostProcessing(true);
		Capture->ShowFlags.SetEyeAdaptation(true);
		Capture->ShowFlags.SetTonemapper(true);
		Capture->ShowFlags.SetBloom(true);
		Capture->ShowFlags.SetAtmosphere(Run.Scenario.AtmosphereEnabled);
		Capture->CaptureScene(); FlushRenderingCommands();
		TArray<FColor> Rgb;
		FReadSurfaceDataFlags RgbFlags(RCM_UNorm); RgbFlags.SetLinearToGamma(false);
		bool Good = Session.RgbTarget->GameThread_GetRenderTargetResource()->ReadPixels(Rgb, RgbFlags);
		for (auto& Pixel : Rgb) Pixel.A = 255;
		const FString RgbPath = FPaths::Combine(Folder, TEXT("rgb_000000.png"));
		Good &= BastionExport::SavePng(RgbPath, Run.Scenario.Width, Run.Scenario.Height, Rgb);
		if (!Good) return Fail(TEXT("Persistent RGB capture or PNG output failed"));
		for (int32 Index = 0; Index < Session.LabelMeshes.Num(); ++Index)
		{
			auto* Mesh = Session.LabelMeshes[Index].Get();
			if (!IsValid(Mesh)) return Fail(TEXT("A persistent target mesh was lost before mask capture"));
			for (int32 Slot = 0; Slot < Mesh->GetNumMaterials(); ++Slot) Mesh->SetMaterial(Slot, Session.LabelMaterials[Index].Get());
		}
		Session.ContinuousPhase = 1;
		Session.SettleTicks = 2;
		return EResult::Pending;
	}
	if (Session.ContinuousPhase == 1)
	{
		auto* Capture = Session.Actor->GetCaptureComponent2D();
		Capture->TextureTarget = Session.MaskTarget.Get();
		Capture->CaptureSource = ESceneCaptureSource::SCS_SceneColorHDR;
		Capture->ShowFlags.SetPostProcessing(false);
		Capture->ShowFlags.SetEyeAdaptation(false);
		Capture->ShowFlags.SetTonemapper(false);
		Capture->ShowFlags.SetBloom(false);
		Capture->ShowFlags.SetAtmosphere(false);
		Capture->ShowFlags.SetLighting(true);
		Capture->CaptureScene(); FlushRenderingCommands();
		TArray<FLinearColor> Linear;
		FReadSurfaceDataFlags MaskFlags(RCM_MinMax); MaskFlags.SetLinearToGamma(false);
		bool Good = Session.MaskTarget->GameThread_GetRenderTargetResource()->ReadLinearColorPixels(Linear, MaskFlags);
		TSet<int32> ValidIds; ValidIds.Add(0);
		TMap<int32, int32> Counts;
		for (const auto& Object : Run.Loaded) { ValidIds.Add(Object.InstanceId); Counts.Add(Object.InstanceId, 0); }
		bool PaletteValid = true;
		TArray<FColor> Mask; Mask.Reserve(Linear.Num());
		for (const auto& Pixel : Linear)
		{
			const int32 Id = FMath::RoundToInt(Pixel.R * 255.0f);
			PaletteValid &= ValidIds.Contains(Id) && FMath::Abs(Pixel.R * 255.0f - Id) < 0.1f
				&& FMath::Abs(Pixel.G) < 0.0001f && FMath::Abs(Pixel.B) < 0.0001f;
			Counts.FindOrAdd(Id)++;
			Mask.Add(FColor(uint8(FMath::Clamp(Id, 0, 255)), 0, 0, 255));
		}
		Good &= PaletteValid;
		const FString MaskPath = FPaths::Combine(Folder, TEXT("instance_000000.png"));
		Good &= BastionExport::SavePng(MaskPath, Run.Scenario.Width, Run.Scenario.Height, Mask);
		for (int32 Index = 0; Index < Session.LabelMeshes.Num(); ++Index)
		{
			auto* Mesh = Session.LabelMeshes[Index].Get();
			if (!IsValid(Mesh) || !Session.Originals.IsValidIndex(Index)) return Fail(TEXT("A persistent mesh or original material was lost after mask capture"));
			for (int32 Slot = 0; Slot < Session.Originals[Index].Value.Num(); ++Slot)
				Mesh->SetMaterial(Slot, Session.Originals[Index].Value[Slot]);
		}
		if (!Good || !BastionExport::WriteContinuousFrame(Run, Run.CompletedFrames, Counts, PaletteValid))
			return Fail(TEXT("Mask readback, exact label palette, or frame manifest write failed"));
		Session.ContinuousPhase = 0;
		return EResult::Succeeded;
	}
	return Fail(TEXT("Invalid persistent capture phase"));
}

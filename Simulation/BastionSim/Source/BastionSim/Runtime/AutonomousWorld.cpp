#include "AutonomousWorld.h"
#include "ScenarioConfig.h"
#include "PackageLoader.h"
#include "RenderAdapter.h"
#include "Engine/World.h"
#include "Components/StaticMeshComponent.h"
#include "GameFramework/Actor.h"
#include "Misc/Paths.h"
#include "Misc/FileHelper.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformTime.h"
#include "HAL/IConsoleManager.h"
#include "Serialization/JsonSerializer.h"

namespace
{
    FVector V(const TArray<TSharedPtr<FJsonValue>>& A){return FVector(A[0]->AsNumber(),A[1]->AsNumber(),A[2]->AsNumber());}
    FVector V(const TSharedPtr<FJsonObject>& O,const FString& K){return V(O->GetArrayField(K));}
    FVector UEVector(const FVector& A){return FVector(A.X,-A.Y,A.Z);}
    TArray<TSharedPtr<FJsonValue>> JV(const FVector& V)
    {return {MakeShared<FJsonValueNumber>(V.X),MakeShared<FJsonValueNumber>(V.Y),MakeShared<FJsonValueNumber>(V.Z)};}
    bool Write(const FString& P,const TSharedPtr<FJsonObject>& O)
    { FString S;return FJsonSerializer::Serialize(O.ToSharedRef(),TJsonWriterFactory<>::Create(&S))
        && FFileHelper::SaveStringToFile(S,*(P+TEXT(".tmp")),FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM)
        && IFileManager::Get().Move(*P,*(P+TEXT(".tmp")),true,true); }
}

FBastionAutonomousWorld::FBastionAutonomousWorld(UWorld* InWorld,const FString& InRoot):World(InWorld),Root(FPaths::ConvertRelativePathToFull(InRoot))
{
    Started=FPlatformTime::Seconds(); Run.Live=true; Run.AsyncCapture=true; Run.AsyncRoot=Root;
    TSharedPtr<FJsonObject> Settings; FBastionError E;
    if (!BastionConfig::ReadJson(FPaths::Combine(Root,TEXT("world.json")),Settings,E)
        || !BastionConfig::LoadScenario(FPaths::Combine(Root,TEXT("scene.json")),Run.Scenario,E)
        || !FFileHelper::LoadFileToArray(Trajectory,*FPaths::Combine(Root,TEXT("trajectory.bin"))))
    {Failed=true;Error=TEXT("Cannot load autonomous world inputs");return;}
    if (Trajectory.Num()<40 || FMemory::Memcmp(Trajectory.GetData(),"BSTTRJ02",8))
    {Failed=true;Error=TEXT("Invalid GMAT trajectory header");return;}
    uint32 Version=0,N=0; FMemory::Memcpy(&Version,Trajectory.GetData()+8,4);FMemory::Memcpy(&N,Trajectory.GetData()+12,4);
    FMemory::Memcpy(&Samples,Trajectory.GetData()+16,8);FMemory::Memcpy(&Step,Trajectory.GetData()+24,8);FMemory::Memcpy(&Duration,Trajectory.GetData()+32,8);
    if (Version!=2 || N<3 || Samples<2 || !FMath::IsFinite(Step) || Step<=0 || !FMath::IsFinite(Duration)
        || Trajectory.Num()!=40+int64(N)*int64(Samples)*48)
    {Failed=true;Error=TEXT("Trajectory length or sampling contract invalid");return;}
    EntityCount=int32(N);PhysicalCount=EntityCount-2;Targets=int32(Settings->GetNumberField(TEXT("targets")));
    Fps=int32(Settings->GetNumberField(TEXT("fps")));double RequestedDuration=Duration;
    if(Settings->TryGetNumberField(TEXT("run_duration_s"),RequestedDuration))
    {
        if(!FMath::IsFinite(RequestedDuration) || RequestedDuration<=0 || RequestedDuration>Duration){Failed=true;Error=TEXT("Requested duration outside prepared trajectory");return;}
        Duration=RequestedDuration;
    }
    LastFrame=FMath::RoundToInt64(Duration*Fps)-1;
    // Resume (T06): start the world at a given frame and continue capture numbering from a base.
    double StartFrame=0,CaptureBase=0;
    if(Settings->TryGetNumberField(TEXT("start_frame"),StartFrame))
    {
        if(!FMath::IsFinite(StartFrame) || StartFrame<0 || StartFrame>double(LastFrame) || StartFrame!=FMath::FloorToDouble(StartFrame))
        {Failed=true;Error=TEXT("start_frame must be an integer frame inside the requested duration");return;}
        Frame=int64(StartFrame);
    }
    if(Settings->TryGetNumberField(TEXT("capture_index_base"),CaptureBase))
    {
        if(!FMath::IsFinite(CaptureBase) || CaptureBase<0 || CaptureBase>2147483000.0 || CaptureBase!=FMath::FloorToDouble(CaptureBase))
        {Failed=true;Error=TEXT("capture_index_base must be a nonnegative integer");return;}
        Captures=int32(CaptureBase);ConsumedCaptures=Captures;
    }
    {
        const FString Fault=FPlatformMisc::GetEnvironmentVariable(TEXT("BASTION_FAULT"));
        if(Fault.StartsWith(TEXT("native@")))FaultAtS=FCString::Atod(*Fault.Mid(7));
    }
    double Capacity=128;
    if(Settings->TryGetNumberField(TEXT("capture_capacity"),Capacity))Run.AsyncCapacity=FMath::Clamp(int32(Capacity),1,128);
    Capacity=512;if(Settings->TryGetNumberField(TEXT("spool_capacity"),Capacity))SpoolCapacity=FMath::Clamp(int32(Capacity),1,4096);
    SunDistance0=Settings->GetNumberField(TEXT("sun_distance_0_m"));
    auto Roles=Settings->GetObjectField(TEXT("background_roles"));
    EarthField=Roles->GetStringField(TEXT("earth"));StarField=Roles->GetStringField(TEXT("stars"));
    SunField=Roles->GetStringField(TEXT("sun"));MoonField=Roles->GetStringField(TEXT("moon"));
    for (const auto& Value:Settings->GetArrayField(TEXT("motion")))
    {
        auto O=Value->AsObject();FMotion M;M.Field=O->GetStringField(TEXT("field"));
        FVector R=V(O,TEXT("rotation_deg"));M.Initial=FRotator(R.X,R.Y,R.Z).Quaternion();
        FVector W=V(O,TEXT("angular_velocity_ue_world"));M.Rate=W.Size();if(M.Rate>0)M.Axis=W/M.Rate;
        M.Offset=V(O,TEXT("offset_ue_m"));M.Radius=O->GetNumberField(TEXT("radius_m"));
        M.Speed=O->GetNumberField(TEXT("max_speed_m_s"));M.Acceleration=O->GetNumberField(TEXT("max_acceleration_m_s2"));
        M.InterpolationError=O->GetNumberField(TEXT("hermite_position_error_bound_m"));
        double Scale=1;if(O->TryGetNumberField(TEXT("scale"),Scale)){if(!FMath::IsFinite(Scale) || Scale<=0){Failed=true;Error=TEXT("Motion scale must be positive");return;}M.Scale=Scale;}
        Motion.Add(M);
    }
    if (Motion.Num()!=PhysicalCount || Targets<=0 || Targets>=PhysicalCount || Fps<1 || Fps>120)
    {Failed=true;Error=TEXT("Motion identity/count mismatch");return;}
    const TSharedPtr<FJsonObject>* Sensor=nullptr;
    if(Settings->TryGetObjectField(TEXT("sensor"),Sensor))
    {
        const TArray<TSharedPtr<FJsonValue>>* Sizes=nullptr;
        if(!(*Sensor)->TryGetNumberField(TEXT("blur_radius_px"),SensorBlurPx) || !(*Sensor)->TryGetNumberField(TEXT("draw_from_px"),SensorLowPx)
            || !(*Sensor)->TryGetNumberField(TEXT("earth_radius_m"),EarthRadius) || !(*Sensor)->TryGetNumberField(TEXT("moon_radius_m"),MoonRadius)
            || !(*Sensor)->TryGetArrayField(TEXT("diameters_m"),Sizes) || Sizes->Num()!=PhysicalCount || SensorBlurPx<0 || SensorLowPx<=0)
        {Failed=true;Error=TEXT("Invalid sensor settings");return;}
        for(const auto& Value:*Sizes)Diameters.Add(Value->AsNumber());
        for(int32 I=Targets;I<PhysicalCount;++I)Run.SensorObservers.Add(Motion[I].Field,I+1);
        Run.SensorMode=true;
    }
    for (const auto& Value:Settings->GetArrayField(TEXT("cameras")))
    {
        auto O=Value->AsObject();FCamera C;C.Id=O->GetStringField(TEXT("id"));C.Host=O->GetStringField(TEXT("host_field"));
        C.Entity=int32(O->GetNumberField(TEXT("entity")));FVector R=V(O,TEXT("rotation_deg"));C.Initial=FRotator(R.X,R.Y,R.Z).Quaternion();
        C.Offset=V(O,TEXT("offset_ue_m"));Cameras.Add(C);
    }
    if (Cameras.Num()!=PhysicalCount-Targets){Failed=true;Error=TEXT("All observer cameras required");return;}
    for (const auto& Object:Run.Scenario.Objects) if (Object.InstanceId==0)InitialBackgrounds.Add(Object.SceneField,Object.Transform);
    BastionPackages::Load(World,Run);if(Run.RequiredFailure){Failed=true;Error=TEXT("Required world packages failed to load");return;}
    IFileManager::Get().MakeDirectory(*FPaths::Combine(Root,TEXT("spool")),true);
    if(auto* Max=IConsoleManager::Get().FindConsoleVariable(TEXT("t.MaxFPS")))Max->Set(float(Fps*4),ECVF_SetByCode);
    if(auto* Sync=IConsoleManager::Get().FindConsoleVariable(TEXT("r.VSync")))Sync->Set(0,ECVF_SetByCode);
    Run.FrameIndex=-1;BastionRender::CapturePersistent(World,Run);WarmUntil=FPlatformTime::Seconds()+2;
    Positions.SetNum(EntityCount);Velocities.SetNum(EntityCount);Progress(TEXT("initializing"));
}

void FBastionAutonomousWorld::Sample(double Time)
{
    const uint64 I=FMath::Min<uint64>(Samples-2,uint64(Time/Step));const double U=(Time-I*Step)/Step;
    const double* A=reinterpret_cast<const double*>(Trajectory.GetData()+40+I*EntityCount*48);
    const double* B=A+EntityCount*6;
    for(int32 J=0;J<EntityCount;++J)
    {
        FVector P(A[J*6],A[J*6+1],A[J*6+2]),V0(A[J*6+3],A[J*6+4],A[J*6+5]);
        FVector Q(B[J*6],B[J*6+1],B[J*6+2]),V1(B[J*6+3],B[J*6+4],B[J*6+5]);
        Positions[J]=(2*U*U*U-3*U*U+1)*P+(U*U*U-2*U*U+U)*Step*V0+(-2*U*U*U+3*U*U)*Q+(U*U*U-U*U)*Step*V1;
        Velocities[J]=(6*U*U-6*U)/Step*P+(3*U*U-4*U+1)*V0+(-6*U*U+6*U)/Step*Q+(3*U*U-2*U)*V1;
    }
}

void FBastionAutonomousWorld::Apply(double Time)
{
    TMap<FString,FTransform> Poses;
    for(int32 I=0;I<PhysicalCount;++I)
    {
        const auto& M=Motion[I];FQuat D(M.Axis,M.Rate*Time);
        Poses.Add(M.Field,FTransform(D*M.Initial,(UEVector(Positions[I])+D.RotateVector(M.Offset))*100,FVector(M.Scale)));
    }
    auto Earth=InitialBackgrounds[EarthField];Earth.SetRotation(FQuat(FVector::UpVector,-2*PI*1.00273781191135448*Time/86400)*Earth.GetRotation());Poses.Add(EarthField,Earth);
    auto Moon=InitialBackgrounds[MoonField];Moon.SetLocation(UEVector(Positions[PhysicalCount+1])*100);Poses.Add(MoonField,Moon);
    auto Sun=InitialBackgrounds[SunField];Sun.SetLocation(UEVector(Positions[PhysicalCount]).GetSafeNormal()*1e12);
    Sun.SetScale3D(Sun.GetScale3D()*SunDistance0/Positions[PhysicalCount].Size());Poses.Add(SunField,Sun);
    FVector Rays=-UEVector(Positions[PhysicalCount]).GetSafeNormal();FRotator Light=Rays.Rotation();Run.Scenario.LightRotationDeg=FVector(Light.Pitch,Light.Yaw,Light.Roll);
    for(const auto& Loaded:Run.Loaded)if(const auto* Pose=Poses.Find(Loaded.SceneField))
        for(auto* Mesh:Loaded.Meshes)Mesh->GetOwner()->SetActorTransform(*Pose);
}

FTransform FBastionAutonomousWorld::CameraPose(const FCamera& C,double Time) const
{
    const auto& M=Motion[C.Entity];FQuat D(M.Axis,M.Rate*Time);
    return FTransform(D*C.Initial,(UEVector(Positions[C.Entity])+D.RotateVector(C.Offset))*100);
}

bool FBastionAutonomousWorld::Possible(const FCamera& C,double Time,double Horizon) const
{
    const auto Pose=CameraPose(C,Time);const FQuat Inverse=Pose.GetRotation().Inverse();
    const FVector Center=Pose.GetLocation()/100;const auto& Observer=Motion[C.Entity];
    const double F=Run.Scenario.Width/(2*FMath::Tan(FMath::DegreesToRadians(Run.Scenario.HorizontalFov)/2));
    const double Tx=Run.Scenario.Width/(2*F),Ty=Run.Scenario.Height/(2*F);
    for(int32 I=0;I<Targets;++I)
    {
        const auto& M=Motion[I];FVector P=Inverse.RotateVector(UEVector(Positions[I])-Center);
        FVector W=Inverse.RotateVector(UEVector(Velocities[I]-Velocities[C.Entity]));
        FVector A(P.Y,-P.Z,P.X),B((P+W*Horizon).Y,-(P+W*Horizon).Z,(P+W*Horizon).X);
        double R=M.Radius+M.InterpolationError+Observer.InterpolationError+.5*(M.Acceleration+Observer.Acceleration)*Horizon*Horizon;
        R+=2*P.Size()*FMath::Sin(FMath::Min(PI,Observer.Rate*Horizon)/2)+Observer.Rate*C.Offset.Size()*Horizon;
        if(FMath::Max(A.Z,B.Z)+R<=0)continue;
        bool Outside=false;
        for(int32 Axis=0;Axis<2;++Axis)for(int32 Sign:{-1,1})
        {const double Tangent=Axis==0?Tx:Ty;if(FMath::Max(Sign*A[Axis]+Tangent*A.Z,Sign*B[Axis]+Tangent*B.Z)+R*FMath::Sqrt(1+Tangent*Tangent)<0)Outside=true;}
        if(Outside)continue;
        const double ZMin=FMath::Min(A.Z,B.Z)-R;if(ZMin<=0)return true;
        bool Pixels=true;
        for(int32 Axis=0;Axis<2;++Axis)
        {
            const double ZMax=FMath::Max(A.Z,B.Z)+R,NMin=FMath::Min(A[Axis],B[Axis])-R,NMax=FMath::Max(A[Axis],B[Axis])+R;
            const double Low=FMath::Min(NMin/ZMin,NMin/ZMax)*F+(Axis==0?Run.Scenario.Width:Run.Scenario.Height)/2.0-SensorBlurPx;
            const double High=FMath::Max(NMax/ZMin,NMax/ZMax)*F+(Axis==0?Run.Scenario.Width:Run.Scenario.Height)/2.0+SensorBlurPx;
            const double Size=Axis==0?Run.Scenario.Width:Run.Scenario.Height;
            if(FMath::Max(0.0,FMath::CeilToDouble(Low-.5))>FMath::Min(Size-1,FMath::FloorToDouble(High-.5)))Pixels=false;
        }
        if(Pixels)
        {
            const FVector2D Pa(A.X/A.Z*F+Run.Scenario.Width/2.0,A.Y/A.Z*F+Run.Scenario.Height/2.0);
            const FVector2D Pb(B.X/B.Z*F+Run.Scenario.Width/2.0,B.Y/B.Z*F+Run.Scenario.Height/2.0);
            const double Ratio=FMath::Max(FVector2D(A.X,A.Y).Size()/A.Z,FVector2D(B.X,B.Y).Size()/B.Z);
            const double Margin=F*R/ZMin*FMath::Sqrt(1+Ratio*Ratio)+SensorBlurPx;
            const int32 X0=FMath::Max(0,FMath::CeilToInt(FMath::Min(Pa.X,Pb.X)-Margin-.5));
            const int32 X1=FMath::Min(Run.Scenario.Width-1,FMath::FloorToInt(FMath::Max(Pa.X,Pb.X)+Margin-.5));
            const int32 Y0=FMath::Max(0,FMath::CeilToInt(FMath::Min(Pa.Y,Pb.Y)-Margin-.5));
            const int32 Y1=FMath::Min(Run.Scenario.Height-1,FMath::FloorToInt(FMath::Max(Pa.Y,Pb.Y)+Margin-.5));
            if(int64(X1-X0+1)*int64(Y1-Y0+1)>4096)return true;
            const FVector2D Delta=Pb-Pa;const double Length2=Delta.SizeSquared();
            for(int32 Y=Y0;Y<=Y1;++Y)for(int32 X=X0;X<=X1;++X)
            {
                const FVector2D Pixel(X+.5,Y+.5);const double Fraction=Length2>0?FMath::Clamp(FVector2D::DotProduct(Pixel-Pa,Delta)/Length2,0.0,1.0):0;
                if((Pixel-(Pa+Fraction*Delta)).Size()<=Margin+1e-9)return true;
            }
        }
    }
    return false;
}

void FBastionAutonomousWorld::PrepareSensor(const FCamera& C,FJsonObject& Metadata)
{
    // Which bodies are wide enough to draw. The packet lists its image planes, so a frame without any is only metadata.
    Run.SensorHidden={StarField,SunField};Run.SensorTiles.Reset();Run.SensorBodies=false;
    const FVector Center=Run.Scenario.Camera.GetLocation()/100;const FQuat Inverse=Run.Scenario.Camera.GetRotation().Inverse();
    const double W=Run.Scenario.Width,H=Run.Scenario.Height,F=W/(2*FMath::Tan(FMath::DegreesToRadians(Run.Scenario.HorizontalFov)/2));
    const double Cone=FMath::Atan(FMath::Sqrt(W*W+H*H)/(2*F));
    auto Seen=[&](const FVector& Body,double Radius)
    {
        const FVector P=Inverse.RotateVector(Body-Center);const double Range=P.Size();
        return Range<=Radius || FMath::Acos(FMath::Clamp(P.X/Range,-1.0,1.0))<=Cone+FMath::Asin(Radius/Range)+.01;
    };
    if(Seen(FVector::ZeroVector,EarthRadius) || Seen(UEVector(Positions[PhysicalCount+1]),MoonRadius))Run.SensorBodies=true;
    for(int32 I=0;I<PhysicalCount;++I)
    {
        if(I==C.Entity)continue;
        const FVector P=Inverse.RotateVector(UEVector(Positions[I])-Center);const double Size=Diameters[I]*F/FMath::Max(P.Size(),1.0);
        const double U=W/2+F*P.Y/P.X,V=H/2-F*P.Z/P.X,Reach=Size+SensorBlurPx;
        if(Size<SensorLowPx || P.X<=0 || U< -Reach || V< -Reach || U>W+Reach || V>H+Reach){Run.SensorHidden.Add(Motion[I].Field);continue;}
        FBastionSensorTile Tile;Tile.Label=I+1;const double Need=1.2*Size+8;
        if(Need>512){Tile.Size=int32(FMath::Max(W,H));Tile.Samples=1024;}
        else
        {
            Tile.Size=16;while(Tile.Size<Need)Tile.Size*=2;
            Tile.Samples=FMath::Min(1024,Tile.Size*16);
            Tile.X0=FMath::FloorToInt(U)-Tile.Size/2;Tile.Y0=FMath::FloorToInt(V)-Tile.Size/2;
        }
        Run.SensorTiles.Add(Tile);
    }
    Metadata.SetNumberField(TEXT("packet_version"),3);Metadata.SetNumberField(TEXT("sun_intensity"),Run.Scenario.SunIntensity);
    TArray<TSharedPtr<FJsonValue>> Planes;
    auto Add=[&](const TCHAR* Kind,int32 Width,int32 Height,const FBastionSensorTile* Tile)
    {
        auto P=MakeShared<FJsonObject>();P->SetStringField(TEXT("kind"),Kind);P->SetNumberField(TEXT("width"),Width);P->SetNumberField(TEXT("height"),Height);
        if(Tile){P->SetNumberField(TEXT("label"),Tile->Label);P->SetNumberField(TEXT("x0"),Tile->X0);P->SetNumberField(TEXT("y0"),Tile->Y0);P->SetNumberField(TEXT("size"),Tile->Size);}
        Planes.Add(MakeShared<FJsonValueObject>(P));
    };
    if(Run.SensorBodies)Add(TEXT("bodies_rgba16f"),Run.Scenario.Width,Run.Scenario.Height,nullptr);
    for(const auto& Tile:Run.SensorTiles){Add(TEXT("tile_rgba16f"),Tile.Samples,Tile.Samples,&Tile);Add(TEXT("tile_label_u16"),Tile.Samples,Tile.Samples,&Tile);}
    Metadata.SetArrayField(TEXT("planes"),Planes);
}

void FBastionAutonomousWorld::Progress(const FString& Status)
{
    auto O=MakeShared<FJsonObject>();O->SetStringField(TEXT("status"),Status);O->SetStringField(TEXT("phase"),TEXT("autonomous Unreal world"));
    O->SetNumberField(TEXT("elapsed_s"),double(Frame)/Fps);O->SetNumberField(TEXT("total_s"),Duration);
    O->SetNumberField(TEXT("wall_s"),FPlatformTime::Seconds()-Started);O->SetNumberField(TEXT("world_ticks"),WorldTicks);
    O->SetNumberField(TEXT("captures"),Captures);O->SetNumberField(TEXT("observer_count"),Cameras.Num());O->SetNumberField(TEXT("population"),Targets);
    O->SetBoolField(TEXT("waits_for_png_or_ack"),false);O->SetBoolField(TEXT("asynchronous_gpu_readback"),true);
    O->SetNumberField(TEXT("capture_inactive_simulation_s"),InactiveSimulation);O->SetNumberField(TEXT("capture_inactive_wall_s"),InactiveWall);
    O->SetNumberField(TEXT("capture_inactive_speed_x"),InactiveWall>0?InactiveSimulation/InactiveWall:0);
    int32 Readbacks=0,Writes=0;BastionRender::AsyncQueueCounts(Run,Readbacks,Writes);
    O->SetNumberField(TEXT("gpu_readbacks_pending"),Readbacks);O->SetNumberField(TEXT("packet_writes_pending"),Writes);
    O->SetNumberField(TEXT("consumer_backlog"),Captures-ConsumedCaptures);O->SetNumberField(TEXT("backpressure_ticks"),BackpressureTicks);
    O->SetStringField(TEXT("error"),Error);Write(FPaths::Combine(Root,TEXT("progress.json")),O);
}

void FBastionAutonomousWorld::Finish(bool Success)
{
    if(Finished)return;Finished=true;Progress(Success?TEXT("world_completed"):TEXT("failed"));
    auto O=MakeShared<FJsonObject>();O->SetStringField(TEXT("status"),Success?TEXT("completed"):TEXT("failed"));
    O->SetNumberField(TEXT("scene_initializations"),Run.SceneInitializations);O->SetNumberField(TEXT("captures"),Captures);
    O->SetNumberField(TEXT("world_ticks"),WorldTicks);O->SetNumberField(TEXT("elapsed_s"),double(Frame)/Fps);
    O->SetNumberField(TEXT("wall_s"),FPlatformTime::Seconds()-Started);O->SetStringField(TEXT("error"),Error);
    O->SetNumberField(TEXT("capture_inactive_simulation_s"),InactiveSimulation);O->SetNumberField(TEXT("capture_inactive_wall_s"),InactiveWall);
    O->SetNumberField(TEXT("capture_inactive_speed_x"),InactiveWall>0?InactiveSimulation/InactiveWall:0);
    O->SetNumberField(TEXT("capture_active_simulation_s"),CaptureSimulation);O->SetNumberField(TEXT("capture_active_wall_s"),CaptureWall);
    O->SetNumberField(TEXT("backpressure_ticks"),BackpressureTicks);O->SetNumberField(TEXT("capture_capacity"),Run.AsyncCapacity);O->SetNumberField(TEXT("spool_capacity"),SpoolCapacity);
    O->SetBoolField(TEXT("capture_inactive_speed_greater_than_one"),InactiveWall>0 && InactiveSimulation/InactiveWall>1);
    Write(FPaths::Combine(Root,TEXT("native-world.json")),O);
    FPlatformMisc::RequestExitWithStatus(true,Success?0:2);
}

void FBastionAutonomousWorld::Tick()
{
    if(Failed){Finish(false);return;}if(Finished || FPlatformTime::Seconds()<WarmUntil)return;
    const double TickWall=FPlatformTime::Seconds();
    if(PreviousTickWall>0 && (PreviousAdvance>0 || !Draining))
    {
        const double Interval=TickWall-PreviousTickWall;
        if(PreviousInactive){InactiveSimulation+=PreviousAdvance;InactiveWall+=Interval;}
        else{CaptureSimulation+=PreviousAdvance;CaptureWall+=Interval;}
    }
    PreviousTickWall=TickWall;PreviousAdvance=0;PreviousInactive=false;
    bool Idle=false;if(!BastionRender::PollAsync(Run,Idle)){Error=TEXT("Asynchronous readback/write failed; recording incomplete");Finish(false);return;}
    if(Draining){if(Idle)Finish(true);return;}
    if(TickWall-LastWatermark>=.25)
    {
        LastWatermark=TickWall;TSharedPtr<FJsonObject> Watermark;FBastionError WatermarkError;double Count=0;
        if(BastionConfig::ReadJson(FPaths::Combine(Root,TEXT("consumer-progress.json")),Watermark,WatermarkError)
            && Watermark->TryGetNumberField(TEXT("consumed_captures"),Count) && Count>=0 && Count<=Captures)
            ConsumedCaptures=FMath::Max(ConsumedCaptures,int32(Count));
    }
    const double Time=double(Frame)/Fps;
    if(FaultAtS>=0 && Time>=FaultAtS)
    {Error=FString::Printf(TEXT("BASTION_FAULT injected native failure at %.3f s (world frame %lld)"),Time,Frame);Finish(false);return;}
    if(!FrameStarted){Sample(Time);Apply(Time);++WorldTicks;FrameStarted=true;FrameAny=false;NextCamera=0;}
    for(;NextCamera<Cameras.Num();++NextCamera)
    {
        auto& C=Cameras[NextCamera];
        // Event tail includes first absent frame + padding, not last visible + padding.
        const bool Candidate=Possible(C,Time,.5);if(Candidate)C.HoldUntil=Frame+1+FMath::CeilToInt64(.5*Fps);
        if(!Candidate && Frame>C.HoldUntil)continue;FrameAny=true;
        if(Captures-ConsumedCaptures>=SpoolCapacity)
        {++BackpressureTicks;if(TickWall-LastProgress>=1){Progress(TEXT("recording_backpressure"));LastProgress=TickWall;}return;}
        Run.Scenario.Camera=CameraPose(C,Time);Run.HiddenSceneField=C.Host;
        for(const auto& Loaded:Run.Loaded)if(Loaded.SceneField==StarField)for(auto* Mesh:Loaded.Meshes)Mesh->GetOwner()->SetActorLocation(Run.Scenario.Camera.GetLocation());
        Run.FrameIndex=Captures;auto O=MakeShared<FJsonObject>();O->SetNumberField(TEXT("capture_index"),Captures);
        O->SetNumberField(TEXT("world_frame_index"),Frame);O->SetNumberField(TEXT("timestamp_s"),Time);
        O->SetStringField(TEXT("observer_id"),C.Id);O->SetNumberField(TEXT("observer_index"),C.Entity);
        O->SetNumberField(TEXT("width"),Run.Scenario.Width);O->SetNumberField(TEXT("height"),Run.Scenario.Height);
        O->SetArrayField(TEXT("camera_position_ue_m"),JV(Run.Scenario.Camera.GetLocation()/100));FRotator R=Run.Scenario.Camera.Rotator();
        O->SetArrayField(TEXT("camera_rotation_deg"),JV(FVector(R.Pitch,R.Yaw,R.Roll)));
        if(Run.SensorMode)PrepareSensor(C,*O);
        FJsonSerializer::Serialize(O,TJsonWriterFactory<>::Create(&Run.AsyncMetadata));
        const auto Result=BastionRender::CapturePersistent(World,Run);
        if(Result==BastionRender::EResult::Pending)
        {++BackpressureTicks;if(TickWall-LastProgress>=1){Progress(TEXT("recording_backpressure"));LastProgress=TickWall;}return;}
        if(Result==BastionRender::EResult::Failed){Error=Run.Errors.IsEmpty()?TEXT("Asynchronous capture failed"):Run.Errors.Last().Message;Finish(false);return;}
        ++Captures;
    }
    if(FPlatformTime::Seconds()-LastProgress>=1){Progress(TEXT("running"));LastProgress=FPlatformTime::Seconds();}
    if(Frame==LastFrame){Draining=true;return;}
    int64 Delta=1;
    if(!FrameAny)
    {
        for(double Seconds:{10.0,1.0})
        {
            const int64 Candidate=FMath::Min(LastFrame-Frame,FMath::RoundToInt64(Seconds*Fps));bool Safe=true;
            for(const auto& C:Cameras)if(Possible(C,Time,double(Candidate)/Fps+.5)){Safe=false;break;}
            if(Safe){Delta=Candidate;break;}
        }
    }
    const int64 Advance=FMath::Min(Delta,LastFrame-Frame);
    PreviousAdvance=double(Advance)/Fps;PreviousInactive=!FrameAny && Idle;
    Frame+=Advance;
    FrameStarted=false;
}

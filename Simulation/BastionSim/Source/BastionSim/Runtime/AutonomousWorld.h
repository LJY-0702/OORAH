#pragma once
#include "CoreMinimal.h"
#include "RunTypes.h"
class UWorld;

class FBastionAutonomousWorld
{
public:
    FBastionAutonomousWorld(UWorld* World,const FString& Root);
    void Tick();
private:
    struct FMotion
    {
        FString Field;
        FQuat Initial=FQuat::Identity;
        FVector Axis=FVector::UpVector,Offset=FVector::ZeroVector;
        double Rate=0,Radius=0,Speed=0,Acceleration=0,InterpolationError=0;
        double Scale=1; // D3 (T08): uniform model scale so the bounding sphere diameter equals size_m
    };
    struct FCamera
    {
        FString Id,Host;
        int32 Entity=0;
        FQuat Initial=FQuat::Identity;
        FVector Offset=FVector::ZeroVector;
        int64 HoldUntil=-1;
    };
    UWorld* World=nullptr;
    FString Root;
    FBastionRun Run;
    TArray64<uint8> Trajectory;
    TArray<FMotion> Motion;
    TArray<FCamera> Cameras;
    TArray<FVector> Positions,Velocities;
    int32 EntityCount=0,PhysicalCount=0,Targets=0,Fps=30,Captures=0;
    uint64 Samples=0;
    double Step=0,Duration=0,Started=0,WarmUntil=0,LastProgress=-100,Era0=0,SunDistance0=1;
    int64 Frame=0,LastFrame=0,WorldTicks=0;
    double FaultAtS=-1; // T14: BASTION_FAULT=native@<seconds> fault injection (only when the variable is set)
    double PreviousTickWall=0,PreviousAdvance=0,InactiveSimulation=0,InactiveWall=0,CaptureSimulation=0,CaptureWall=0;
    bool PreviousInactive=false;
    bool Failed=false,Draining=false,Finished=false;
    bool FrameStarted=false,FrameAny=false;
    int32 NextCamera=0,ConsumedCaptures=0,SpoolCapacity=512;
    int64 BackpressureTicks=0;
    // Sensor mode (V2-13): spot radius widens the trigger; bodies at least SensorLowPx wide are drawn, smaller ones are not.
    double SensorBlurPx=0,SensorLowPx=0,EarthRadius=0,MoonRadius=0;
    TArray<double> Diameters;
    double LastWatermark=-100;
    FString Error,EarthField,StarField,SunField,MoonField;
    TMap<FString,FTransform> InitialBackgrounds;
    void Sample(double Time);
    void Apply(double Time);
    FTransform CameraPose(const FCamera& Camera,double Time) const;
    bool Possible(const FCamera& Camera,double Time,double Horizon) const;
    void PrepareSensor(const FCamera& Camera,FJsonObject& Metadata);
    void Progress(const FString& Status);
    void Finish(bool Success);
};

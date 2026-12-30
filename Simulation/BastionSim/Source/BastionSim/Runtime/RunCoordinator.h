#pragma once
#include "Subsystems/WorldSubsystem.h"
#include "RunTypes.h"
#include "AutonomousWorld.h"
#include "RunCoordinator.generated.h"

UCLASS()
class BASTIONSIM_API UBastionRunCoordinator : public UTickableWorldSubsystem
{
	GENERATED_BODY()
public:
	virtual bool DoesSupportWorldType(EWorldType::Type Type) const override { return Type == EWorldType::Game; }
	virtual void Tick(float DeltaTime) override;
	virtual TStatId GetStatId() const override { RETURN_QUICK_DECLARE_CYCLE_STAT(UBastionRunCoordinator, STATGROUP_Tickables); }
private:
	bool Initialized = false, AnyFailed = false, OutputReady = false, Rendering = false;
	int32 Index = 0, WarmupTicks = 0;
	TArray<TPair<FString,FString>> Jobs;
	FBastionRun Current;
    TUniquePtr<FBastionAutonomousWorld> Autonomous;
	void InitializeJobs();
	void StartJob();
	void FinishJob(bool Captured);
	bool LiveMode = false, LiveFrameStarted = false;
	FString LiveRoot;
	int32 LiveExpectedFrames = 0, LiveFps = 0;
	double LiveWaitSince = 0, LiveWarmupUntil = 0, LiveReadRetrySince = 0;
	void StartLive();
	void TickLive();
	void EndLive(bool Success);
};

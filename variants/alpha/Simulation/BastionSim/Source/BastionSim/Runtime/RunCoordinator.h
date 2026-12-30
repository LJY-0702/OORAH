#pragma once
#include "Subsystems/WorldSubsystem.h"
#include "RunTypes.h"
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
	int32 Index = 0, WarmupTicks = 0, ContinuousWarmupTicks = 0;
	TArray<TPair<FString,FString>> Jobs;
	TArray<FBastionFrameSample> FrameSamples;
	FString ContinuousScene, ContinuousSamples, ContinuousOutput;
	bool ContinuousMode = false, FrameApplied = false;
	FBastionRun Current;
	void InitializeJobs();
	void StartContinuous();
	void TickContinuous();
	void StartJob();
	void FinishJob(bool Captured);
};

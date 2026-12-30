#include "RunCoordinator.h"
#include "ScenarioConfig.h"
#include "PackageLoader.h"
#include "RenderAdapter.h"
#include "DatasetExporter.h"
#include "Engine/World.h"
#include "Misc/CommandLine.h"
#include "Misc/Parse.h"
#include "Misc/Paths.h"

void UBastionRunCoordinator::InitializeJobs()
{
	FString Scenario, Output, Batch;
	if (FParse::Value(FCommandLine::Get(), TEXT("BastionContinuousScene="), ContinuousScene))
	{
		ContinuousMode = true;
		FParse::Value(FCommandLine::Get(), TEXT("BastionContinuousSamples="), ContinuousSamples);
		FParse::Value(FCommandLine::Get(), TEXT("BastionContinuousOutput="), ContinuousOutput);
		ContinuousScene = FPaths::ConvertRelativePathToFull(ContinuousScene);
		ContinuousSamples = FPaths::ConvertRelativePathToFull(ContinuousSamples);
		ContinuousOutput = FPaths::ConvertRelativePathToFull(ContinuousOutput);
		if (ContinuousSamples.IsEmpty() || ContinuousOutput.IsEmpty()) AnyFailed = true;
		return;
	}
	if (FParse::Value(FCommandLine::Get(), TEXT("BastionBatch="), Batch))
	{
		Batch = FPaths::ConvertRelativePathToFull(Batch);
		TSharedPtr<FJsonObject> Json; FBastionError Error;
		const TArray<TSharedPtr<FJsonValue>>* Values;
		if (!BastionConfig::ReadJson(Batch, Json, Error) || !Json->TryGetArrayField(TEXT("jobs"), Values) || Values->IsEmpty())
		{
			UE_LOG(LogTemp, Error, TEXT("BASTION batch invalid: %s"), *Batch); AnyFailed = true; return;
		}
		for (const auto& Value : *Values)
		{
			const TSharedPtr<FJsonObject>* Job;
			if (!Value->TryGetObject(Job) || !(*Job)->TryGetStringField(TEXT("scenario"), Scenario) || !(*Job)->TryGetStringField(TEXT("output"), Output) || Scenario.IsEmpty() || Output.IsEmpty()) { AnyFailed = true; continue; }
			Jobs.Emplace(FPaths::ConvertRelativePathToFull(FPaths::GetPath(Batch), Scenario), FPaths::ConvertRelativePathToFull(FPaths::GetPath(Batch), Output));
		}
	}
	else if (FParse::Value(FCommandLine::Get(), TEXT("BastionScenario="), Scenario))
	{
		if (!FParse::Value(FCommandLine::Get(), TEXT("BastionOutput="), Output) || Output.IsEmpty()) { AnyFailed = true; return; }
		Jobs.Emplace(FPaths::ConvertRelativePathToFull(Scenario), FPaths::ConvertRelativePathToFull(Output));
	}
}

void UBastionRunCoordinator::StartContinuous()
{
	Current = FBastionRun();
	Current.Output = ContinuousOutput;
	Current.Continuous = true;
	FBastionError Error;
	if (!BastionConfig::LoadScenario(ContinuousScene, Current.Scenario, Error))
	{
		Current.Errors.Add(Error); AnyFailed = true; return;
	}
	if (!BastionConfig::LoadFrameSamples(ContinuousSamples, Current.Scenario, FrameSamples, Error))
	{
		Current.Errors.Add(Error); AnyFailed = true; return;
	}
	OutputReady = BastionExport::BeginContinuous(Current, FrameSamples.Num());
	if (!OutputReady) { AnyFailed = true; return; }
	BastionPackages::Load(GetWorld(), Current);
	if (Current.RequiredFailure)
	{
		AnyFailed = true;
		BastionExport::FinishContinuous(Current, false);
		return;
	}
	Current.ExpectedFrames = FrameSamples.Num();
	// Give the newly loaded persistent scene one initial render-proxy warmup.
	// This is paid once per run; later samples retain all actors and skip the old per-frame 60-tick wait.
	ContinuousWarmupTicks = 60;
}

void UBastionRunCoordinator::TickContinuous()
{
	if (AnyFailed || !OutputReady)
	{
		if (OutputReady) BastionExport::FinishContinuous(Current, false);
		UE_LOG(LogTemp, Error, TEXT("BASTION continuous sequence failed before rendering"));
		for (const auto& Error : Current.Errors) UE_LOG(LogTemp, Warning, TEXT("BASTION %s at %s: %s"), *Error.Code, *Error.Location, *Error.Message);
		BastionPackages::Clear(Current);
		BastionPackages::ClearCache();
		FPlatformMisc::RequestExitWithStatus(true, 2);
		return;
	}
	if (Current.CompletedFrames >= Current.ExpectedFrames)
	{
		const bool Success = BastionExport::FinishContinuous(Current, true);
		Current.RenderSession.Reset();
		BastionPackages::Clear(Current);
		BastionPackages::ClearCache();
		UE_LOG(LogTemp, Display, TEXT("BASTION continuous sequence: %s; %d frames; %s"), Success ? TEXT("success") : TEXT("failed"), Current.CompletedFrames, *Current.Output);
		FPlatformMisc::RequestExitWithStatus(!Success, Success ? 0 : 2);
		return;
	}
	if (ContinuousWarmupTicks > 0) { --ContinuousWarmupTicks; return; }
	if (!FrameApplied)
	{
		const auto& Sample = FrameSamples[Current.CompletedFrames];
		Current.Scenario.TimestampSeconds = Sample.TimestampSeconds;
		Current.Scenario.Camera = Sample.Camera;
		Current.Scenario.HorizontalFov = Sample.HorizontalFov;
		for (auto& Object : Current.Scenario.Objects)
		{
			if (Object.InstanceId == 0) continue;
			if (const FTransform* Transform = Sample.ObjectTransforms.Find(Object.InstanceId)) Object.Transform = *Transform;
		}
		BastionPackages::ApplyTransforms(Current);
		FrameApplied = true;
	}
	Rendering = true;
	const auto Result = BastionRender::CaptureStep(GetWorld(), Current);
	if (Result == BastionRender::EResult::Succeeded) FrameApplied = false;
	else if (Result == BastionRender::EResult::Failed)
	{
		AnyFailed = true;
		BastionExport::FinishContinuous(Current, false);
	}
}

void UBastionRunCoordinator::StartJob()
{
	Current = FBastionRun(); Current.Output = Jobs[Index].Value; Current.Scenario.Source = Jobs[Index].Key;
	OutputReady = BastionExport::Begin(Current);
	FBastionError Error;
	if (!OutputReady || !BastionConfig::LoadScenario(Jobs[Index].Key, Current.Scenario, Error))
	{
		if (OutputReady) Current.Errors.Add(Error);
		Current.RequiredFailure = true; FinishJob(false); return;
	}
	BastionPackages::Load(GetWorld(), Current);
	if (Current.RequiredFailure) { FinishJob(false); return; }
	WarmupTicks = 60;
}

void UBastionRunCoordinator::FinishJob(bool Captured)
{
	const bool Success = OutputReady && BastionExport::Finish(Current, Captured) && Captured && !Current.RequiredFailure;
	AnyFailed |= !Success;
	UE_LOG(LogTemp, Display, TEXT("BASTION job %d: %s; %s"), Index, Success ? TEXT("success") : TEXT("failed"), *Current.Output);
	for (const auto& Error : Current.Errors) UE_LOG(LogTemp, Warning, TEXT("BASTION %s at %s: %s"), *Error.Code, *Error.Location, *Error.Message);
	BastionPackages::Clear(Current); ++Index; WarmupTicks = 0; Rendering = false;
}

void UBastionRunCoordinator::Tick(float DeltaTime)
{
	if (!GetWorld()->HasBegunPlay()) return;
	if (!Initialized) { Initialized = true; InitializeJobs(); if (ContinuousMode) { if (!AnyFailed) StartContinuous(); } else if (Jobs.IsEmpty() && !AnyFailed) return; }
	if (ContinuousMode) { TickContinuous(); return; }
	if (Jobs.IsEmpty() && !AnyFailed) return;
	if (Index >= Jobs.Num())
	{
		BastionPackages::ClearCache();
		// All GPU readbacks and atomic manifest writes have completed. On Windows,
		// graceful engine shutdown discards the requested nonzero process status.
		FPlatformMisc::RequestExitWithStatus(AnyFailed, AnyFailed ? 2 : 0);
		return;
	}
	if (WarmupTicks == 0 && !Rendering) { StartJob(); return; }
	if (WarmupTicks > 0 && --WarmupTicks > 0) return;
	Rendering = true;
	const auto Result = BastionRender::CaptureStep(GetWorld(), Current);
	if (Result != BastionRender::EResult::Pending) FinishJob(Result == BastionRender::EResult::Succeeded);
}

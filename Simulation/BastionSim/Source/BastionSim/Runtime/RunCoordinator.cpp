#include "RunCoordinator.h"
#include "ScenarioConfig.h"
#include "PackageLoader.h"
#include "RenderAdapter.h"
#include "DatasetExporter.h"
#include "Engine/World.h"
#include "Misc/CommandLine.h"
#include "Misc/Parse.h"
#include "Misc/Paths.h"
#include "Misc/FileHelper.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformTime.h"
#include "Serialization/JsonSerializer.h"
#include "Components/StaticMeshComponent.h"
#include "GameFramework/Actor.h"

namespace
{
	bool LiveWrite(const FString& Path, const TSharedPtr<FJsonObject>& Value)
	{
		FString Text;
		return FJsonSerializer::Serialize(Value.ToSharedRef(), TJsonWriterFactory<>::Create(&Text))
			&& FFileHelper::SaveStringToFile(Text, *(Path + TEXT(".tmp")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM)
			&& IFileManager::Get().Move(*Path, *(Path + TEXT(".tmp")), true, true);
	}
}

void UBastionRunCoordinator::InitializeJobs()
{
	FString Scenario, Output, Batch;
	if (FParse::Value(FCommandLine::Get(), TEXT("BastionLive="), LiveRoot))
	{
		LiveMode = true; LiveRoot = FPaths::ConvertRelativePathToFull(LiveRoot); return;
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
    if (!Initialized)
    {
        FString Root;
        if(FParse::Value(FCommandLine::Get(),TEXT("BastionWorld="),Root))
        {Initialized=true;Autonomous=MakeUnique<FBastionAutonomousWorld>(GetWorld(),Root);}
    }
    if(Autonomous){Autonomous->Tick();return;}
	if (!Initialized) { Initialized = true; InitializeJobs(); if (LiveMode) StartLive(); else if (Jobs.IsEmpty() && !AnyFailed) return; }
	if (LiveMode) { TickLive(); return; }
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

void UBastionRunCoordinator::StartLive()
{
	Current = FBastionRun(); Current.Live = true;
	TSharedPtr<FJsonObject> Settings; FBastionError Error; double Frames = 0, Fps = 0, Version = 0;
	if (!BastionConfig::ReadJson(FPaths::Combine(LiveRoot, TEXT("live.json")), Settings, Error)
		|| !Settings->TryGetNumberField(TEXT("schema_version"), Version) || Version != 1
		|| !Settings->TryGetNumberField(TEXT("expected_frames"), Frames) || Frames < 0 || Frames > 2147483647 || Frames != FMath::FloorToDouble(Frames)
		|| !Settings->TryGetNumberField(TEXT("fps"), Fps) || Fps < 1 || Fps > 120 || Fps != FMath::FloorToDouble(Fps))
	{
		Current.Errors.Add({TEXT("invalid_live_settings"), LiveRoot, TEXT("Expected v1, frames 0 (streaming) or positive int32 count and FPS 1..120")}); AnyFailed = true; return;
	}
	LiveExpectedFrames = int32(Frames); LiveFps = int32(Fps);
	IFileManager::Get().MakeDirectory(*FPaths::Combine(LiveRoot, TEXT("ack")), true);
	LiveWaitSince = FPlatformTime::Seconds();
}

void UBastionRunCoordinator::EndLive(bool Success)
{
	auto Result = MakeShared<FJsonObject>();
	Result->SetStringField(TEXT("status"), Success ? TEXT("success") : TEXT("failed"));
	Result->SetNumberField(TEXT("completed_frames"), Index);
	Result->SetNumberField(TEXT("expected_frames"), LiveExpectedFrames);
	Result->SetNumberField(TEXT("scene_initializations"), Current.SceneInitializations);
	TArray<TSharedPtr<FJsonValue>> Errors;
	for (const auto& Error : Current.Errors) Errors.Add(MakeShared<FJsonValueObject>(Error.ToJson()));
	Result->SetArrayField(TEXT("errors"), Errors);
	const bool Written = LiveWrite(FPaths::Combine(LiveRoot, TEXT("native-session.json")), Result);
	// All requested frames, synchronous GPU readbacks and atomic artifacts are
	// complete. Graceful Windows shutdown can hang while releasing multiple
	// capture view states; terminate this dedicated offline capture process.
	FPlatformMisc::RequestExitWithStatus(true, Success && Written ? 0 : 2);
}

void UBastionRunCoordinator::TickLive()
{
	if (AnyFailed) { EndLive(false); return; }
	if (LiveExpectedFrames>0 && Index >= LiveExpectedFrames) { EndLive(true); return; }
	if (!LiveFrameStarted)
	{
		const FString Input = FPaths::Combine(LiveRoot, TEXT("queue"), FString::Printf(TEXT("%06d.json"), Index));
		if (!IFileManager::Get().FileExists(*Input))
		{
			const FString Done=FPaths::Combine(LiveRoot,TEXT("done.json"));
			if (LiveExpectedFrames==0 && IFileManager::Get().FileExists(*Done))
			{
				TSharedPtr<FJsonObject> Final; FBastionError Error; double Count=-1;
				if (!BastionConfig::ReadJson(Done,Final,Error) || !Final->TryGetNumberField(TEXT("completed_frames"),Count) || Count!=Index)
				{ Current.Errors.Add({TEXT("live_done_mismatch"),Done,TEXT("Streaming producer count differs from acknowledged captures")}); EndLive(false); return; }
				LiveExpectedFrames=Index; EndLive(true); return;
			}
			if (FPlatformTime::Seconds() - LiveWaitSince > 120)
			{
				const FString Heartbeat=FPaths::Combine(LiveRoot,TEXT("producer-heartbeat.json"));
				if (LiveExpectedFrames==0 && IFileManager::Get().FileExists(*Heartbeat)
					&& (FDateTime::UtcNow()-IFileManager::Get().GetTimeStamp(*Heartbeat)).GetTotalSeconds()<120) return;
				Current.Errors.Add({TEXT("live_input_timeout"), Input, TEXT("Producer did not provide the next bounded frame within 120 seconds")}); AnyFailed = true;
			}
			return;
		}
		FBastionScenario Next; FBastionError Error; double Frame = -1; FString Snapshot;
		if (!BastionConfig::LoadScenario(Input, Next, Error))
		{
			// FileExists may observe a published name while Windows still holds a
			// transient sharing lock. Retry only the mailbox read, never malformed
			// JSON or missing package inputs, and never substitute another frame.
			if (Error.Code == TEXT("file_unreadable") && Error.Location == Input)
			{
				if (LiveReadRetrySince == 0) LiveReadRetrySince = FPlatformTime::Seconds();
				if (FPlatformTime::Seconds() - LiveReadRetrySince < 5.0) return;
			}
			Current.Errors.Add(Error); AnyFailed = true; return;
		}
		LiveReadRetrySince = 0;
		if (!Next.Definition->TryGetNumberField(TEXT("frame_index"), Frame) || Frame != Index
			|| !Next.Definition->TryGetStringField(TEXT("snapshot_id"), Snapshot) || Snapshot != FString::Printf(TEXT("frame-%06d"), Index)
			|| FMath::Abs(Next.TimestampSeconds - double(Index) / LiveFps) > 1e-9)
		{ Current.Errors.Add({TEXT("live_time_mismatch"), Input, TEXT("Index, snapshot ID and timestamp must match the session clock")}); AnyFailed = true; return; }
		if (Index == 0)
		{
			Current.Scenario = MoveTemp(Next); BastionPackages::Load(GetWorld(), Current);
			if (Current.RequiredFailure) { AnyFailed = true; return; }
			LiveWarmupUntil = FPlatformTime::Seconds() + 2.0;
		}
		else
		{
			if (Next.Objects.Num() != Current.Scenario.Objects.Num() || Next.Width != Current.Scenario.Width || Next.Height != Current.Scenario.Height || Next.AtmosphereEnabled != Current.Scenario.AtmosphereEnabled || Next.EarthLights.Num()!=Current.Scenario.EarthLights.Num() || Next.TargetShadowMode!=Current.Scenario.TargetShadowMode || Next.DiagnosticLinearHdr!=Current.Scenario.DiagnosticLinearHdr)
			{ Current.Errors.Add({TEXT("live_topology_changed"), Input, TEXT("Persistent run requires fixed dimensions, atmosphere mode and package topology")}); AnyFailed = true; return; }
			for (int32 I = 0; I < Next.Objects.Num(); ++I)
			{
				const auto& A = Current.Scenario.Objects[I]; const auto& B = Next.Objects[I];
				if (A.PackageFile != B.PackageFile || A.SceneField != B.SceneField || A.InstanceId != B.InstanceId || A.Required != B.Required)
				{ Current.Errors.Add({TEXT("live_topology_changed"), Input, TEXT("A package or stable ID changed during the persistent run")}); AnyFailed = true; return; }
			}
			Current.Scenario = MoveTemp(Next);
		}
		for (const auto& Loaded : Current.Loaded) for (const auto& Object : Current.Scenario.Objects)
			if (Loaded.SceneField == Object.SceneField) for (auto* Mesh : Loaded.Meshes) Mesh->GetOwner()->SetActorTransform(Object.Transform);
		Current.FrameIndex = Index; Current.SnapshotId = Snapshot; Current.Manifest = MakeShared<FJsonObject>();
		Current.Output = FPaths::Combine(LiveRoot, TEXT("frames"), FString::Printf(TEXT("%06d"), Index));
		if (!BastionExport::Begin(Current)) { AnyFailed = true; return; }
		LiveFrameStarted = true;
	}
	if (FPlatformTime::Seconds() < LiveWarmupUntil) return;
	const auto Result = BastionRender::CapturePersistent(GetWorld(), Current);
	if (Result == BastionRender::EResult::Pending) return;
	const bool Success = Result == BastionRender::EResult::Succeeded && BastionExport::Finish(Current, true);
	if (!Success) { AnyFailed = true; return; }
	if (!LiveWrite(FPaths::Combine(LiveRoot, TEXT("ack"), FString::Printf(TEXT("%06d.json"), Index)), Current.Manifest))
	{ Current.Errors.Add({TEXT("live_ack_failed"), LiveRoot, TEXT("Cannot atomically acknowledge the captured frame")}); AnyFailed = true; return; }
	++Index; LiveFrameStarted = false; LiveWaitSince = FPlatformTime::Seconds();
}

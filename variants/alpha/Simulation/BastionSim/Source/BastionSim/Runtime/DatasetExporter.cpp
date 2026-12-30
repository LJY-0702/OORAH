#include "DatasetExporter.h"
#include "HAL/FileManager.h"
#include "IImageWrapper.h"
#include "IImageWrapperModule.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "HAL/FileManager.h"
#include "Modules/ModuleManager.h"
#include "Serialization/JsonSerializer.h"

namespace
{
	bool SaveJsonAtomic(const FString& Path, const TSharedPtr<FJsonObject>& Json)
	{
		FString Text;
		return Json.IsValid()
			&& FJsonSerializer::Serialize(Json.ToSharedRef(), TJsonWriterFactory<>::Create(&Text))
			&& FFileHelper::SaveStringToFile(Text, *(Path + TEXT(".tmp")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM)
			&& IFileManager::Get().Move(*Path, *(Path + TEXT(".tmp")), true, true);
	}
}

bool BastionExport::Begin(FBastionRun& Run)
{
	if (IFileManager::Get().DirectoryExists(*Run.Output))
	{
		Run.Errors.Add({TEXT("output_exists"), Run.Output, TEXT("Choose a new run directory; existing outputs are never overwritten")});
		return false;
	}
	if (!IFileManager::Get().MakeDirectory(*Run.Output, true))
	{
		Run.Errors.Add({TEXT("output_unwritable"), Run.Output, TEXT("Cannot create run directory")});
		return false;
	}
	return true;
}

bool BastionExport::BeginContinuous(FBastionRun& Run, int32 ExpectedFrames)
{
	Run.ExpectedFrames = ExpectedFrames;
	if (ExpectedFrames < 1 || !Begin(Run)) return false;
	Run.Manifest->SetNumberField(TEXT("schema_version"), 1);
	Run.Manifest->SetStringField(TEXT("status"), TEXT("running"));
	Run.Manifest->SetStringField(TEXT("scope"), TEXT("persistent local scene; timestamped simulation samples; RGB, mask and MP4 streamed during run"));
	Run.Manifest->SetNumberField(TEXT("expected_frame_count"), ExpectedFrames);
	Run.Manifest->SetStringField(TEXT("scenario"), Run.Scenario.Source);
	return SaveJsonAtomic(FPaths::Combine(Run.Output, TEXT("sequence-progress.json")), Run.Manifest);
}

bool BastionExport::SavePng(const FString& Path, int32 Width, int32 Height, const TArray<FColor>& Pixels)
{
	if (Pixels.Num() != Width * Height) return false;
	auto& Module = FModuleManager::LoadModuleChecked<IImageWrapperModule>(TEXT("ImageWrapper"));
	auto Wrapper = Module.CreateImageWrapper(EImageFormat::PNG);
	if (!Wrapper->SetRaw(Pixels.GetData(), int64(Pixels.Num()) * sizeof(FColor), Width, Height, ERGBFormat::BGRA, 8)) return false;
	return FFileHelper::SaveArrayToFile(Wrapper->GetCompressed(), *Path);
}

bool BastionExport::WriteContinuousFrame(FBastionRun& Run, int32 FrameIndex, const TMap<int32, int32>& VisiblePixelCounts, bool PaletteValid)
{
	const FString Folder = FPaths::Combine(Run.Output, TEXT("frames"), FString::Printf(TEXT("%06d"), FrameIndex));
	if (!IFileManager::Get().MakeDirectory(*Folder, true)) return false;
	auto Frame = MakeShared<FJsonObject>();
	Frame->SetNumberField(TEXT("schema_version"), 1);
	Frame->SetStringField(TEXT("status"), TEXT("success"));
	Frame->SetNumberField(TEXT("frame_index"), FrameIndex);
	Frame->SetNumberField(TEXT("timestamp_s"), Run.Scenario.TimestampSeconds);
	Frame->SetNumberField(TEXT("width"), Run.Scenario.Width);
	Frame->SetNumberField(TEXT("height"), Run.Scenario.Height);
	Frame->SetStringField(TEXT("rgb"), TEXT("rgb_000000.png"));
	Frame->SetStringField(TEXT("instance_mask"), TEXT("instance_000000.png"));
	Frame->SetBoolField(TEXT("mask_palette_exact"), PaletteValid);
	Frame->SetStringField(TEXT("mask_encoding"), TEXT("PNG RGB uint8; R=instance_id, G=B=0; background=0; no AA"));
	auto Histogram = MakeShared<FJsonObject>();
	for (const auto& Count : VisiblePixelCounts) Histogram->SetNumberField(FString::FromInt(Count.Key), Count.Value);
	Frame->SetObjectField(TEXT("visible_pixel_counts"), Histogram);
	TArray<TSharedPtr<FJsonValue>> Packages;
	for (const auto& Object : Run.Loaded) Packages.Add(MakeShared<FJsonValueObject>(Object.Provenance));
	Frame->SetArrayField(TEXT("packages"), Packages);
	if (!SaveJsonAtomic(FPaths::Combine(Folder, TEXT("manifest.json")), Frame)) return false;
	Run.CompletedFrames = FrameIndex + 1;
	Run.Manifest->SetNumberField(TEXT("completed_frames"), Run.CompletedFrames);
	Run.Manifest->SetNumberField(TEXT("last_timestamp_s"), Run.Scenario.TimestampSeconds);
	return SaveJsonAtomic(FPaths::Combine(Run.Output, TEXT("sequence-progress.json")), Run.Manifest);
}

bool BastionExport::FinishContinuous(FBastionRun& Run, bool Captured)
{
	const bool Success = Captured && !Run.RequiredFailure && Run.CompletedFrames == Run.ExpectedFrames;
	Run.Manifest->SetNumberField(TEXT("schema_version"), 1);
	Run.Manifest->SetStringField(TEXT("status"), Success ? TEXT("success") : TEXT("failed"));
	Run.Manifest->SetStringField(TEXT("scenario"), Run.Scenario.Source);
	Run.Manifest->SetNumberField(TEXT("expected_frame_count"), Run.ExpectedFrames);
	Run.Manifest->SetNumberField(TEXT("completed_frames"), Run.CompletedFrames);
	Run.Manifest->SetStringField(TEXT("engine_version"), FEngineVersion::Current().ToString());
	TArray<TSharedPtr<FJsonValue>> Errors, Packages;
	for (const auto& Error : Run.Errors) Errors.Add(MakeShared<FJsonValueObject>(Error.ToJson()));
	for (const auto& Object : Run.Loaded) Packages.Add(MakeShared<FJsonValueObject>(Object.Provenance));
	Run.Manifest->SetArrayField(TEXT("errors"), Errors);
	Run.Manifest->SetArrayField(TEXT("packages"), Packages);
	return SaveJsonAtomic(FPaths::Combine(Run.Output, TEXT("manifest.json")), Run.Manifest)
		&& SaveJsonAtomic(FPaths::Combine(Run.Output, TEXT("sequence-progress.json")), Run.Manifest);
}

bool BastionExport::Finish(FBastionRun& Run, bool Captured)
{
	Run.Manifest->SetNumberField(TEXT("schema_version"), 1);
	Run.Manifest->SetStringField(TEXT("status"), Captured && !Run.RequiredFailure ? TEXT("success") : TEXT("failed"));
	Run.Manifest->SetStringField(TEXT("scenario"), Run.Scenario.Source);
	if (Run.Scenario.Definition.IsValid()) Run.Manifest->SetObjectField(TEXT("scenario_definition"), Run.Scenario.Definition);
	Run.Manifest->SetStringField(TEXT("engine_version"), FEngineVersion::Current().ToString());
	Run.Manifest->SetStringField(TEXT("scope"), TEXT("single static opaque mesh per package; one frozen local frame; no dynamics"));
	Run.Manifest->SetNumberField(TEXT("timestamp_s"), Run.Scenario.TimestampSeconds);
	Run.Manifest->SetNumberField(TEXT("width"), Run.Scenario.Width);
	Run.Manifest->SetNumberField(TEXT("height"), Run.Scenario.Height);
	TArray<TSharedPtr<FJsonValue>> Errors, Packages;
	for (const auto& Error : Run.Errors) Errors.Add(MakeShared<FJsonValueObject>(Error.ToJson()));
	for (const auto& Object : Run.Loaded) Packages.Add(MakeShared<FJsonValueObject>(Object.Provenance));
	Run.Manifest->SetArrayField(TEXT("errors"), Errors);
	Run.Manifest->SetArrayField(TEXT("packages"), Packages);
	FString Text;
	if (!FJsonSerializer::Serialize(Run.Manifest.ToSharedRef(), TJsonWriterFactory<>::Create(&Text))) return false;
	const FString Path = FPaths::Combine(Run.Output, TEXT("manifest.json"));
	return FFileHelper::SaveStringToFile(Text, *(Path + TEXT(".tmp")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM)
		&& IFileManager::Get().Move(*Path, *(Path + TEXT(".tmp")), false, true);
}

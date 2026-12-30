#include "DatasetExporter.h"
#include "HAL/FileManager.h"
#include "IImageWrapper.h"
#include "IImageWrapperModule.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "Serialization/JsonSerializer.h"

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

bool BastionExport::SavePng(const FString& Path, int32 Width, int32 Height, const TArray<FColor>& Pixels)
{
	if (Pixels.Num() != Width * Height) return false;
	auto& Module = FModuleManager::LoadModuleChecked<IImageWrapperModule>(TEXT("ImageWrapper"));
	auto Wrapper = Module.CreateImageWrapper(EImageFormat::PNG);
	if (!Wrapper->SetRaw(Pixels.GetData(), int64(Pixels.Num()) * sizeof(FColor), Width, Height, ERGBFormat::BGRA, 8)) return false;
	return FFileHelper::SaveArrayToFile(Wrapper->GetCompressed(), *Path);
}

bool BastionExport::SavePfm(const FString& Path, int32 Width, int32 Height, const TArray<FLinearColor>& Pixels)
{
	static_assert(PLATFORM_LITTLE_ENDIAN, "PFM writer declares little-endian floats");
	if (Pixels.Num()!=Width*Height) return false;
	const FString Header=FString::Printf(TEXT("PF\n%d %d\n-1.0\n"),Width,Height);
	FTCHARToUTF8 Encoded(*Header);
	TArray<uint8> Bytes; Bytes.Append(reinterpret_cast<const uint8*>(Encoded.Get()),Encoded.Length());
	// PFM rows are bottom-to-top, RGB float32; no gamma or range normalization.
	for (int32 Y=Height-1; Y>=0; --Y) for (int32 X=0; X<Width; ++X)
	{
		const auto& Pixel=Pixels[Y*Width+X];
		if (!FMath::IsFinite(Pixel.R) || !FMath::IsFinite(Pixel.G) || !FMath::IsFinite(Pixel.B)) return false;
		const float Values[3]={Pixel.R,Pixel.G,Pixel.B};
		Bytes.Append(reinterpret_cast<const uint8*>(Values),sizeof(Values));
	}
	return FFileHelper::SaveArrayToFile(Bytes,*Path);
}

bool BastionExport::Finish(FBastionRun& Run, bool Captured)
{
	Run.Manifest->SetNumberField(TEXT("schema_version"), 1);
	Run.Manifest->SetStringField(TEXT("status"), Captured && !Run.RequiredFailure ? TEXT("success") : TEXT("failed"));
	Run.Manifest->SetStringField(TEXT("scenario"), Run.Scenario.Source);
	if (Run.Scenario.Definition.IsValid()) Run.Manifest->SetObjectField(TEXT("scenario_definition"), Run.Scenario.Definition);
	Run.Manifest->SetStringField(TEXT("engine_version"), FEngineVersion::Current().ToString());
	Run.Manifest->SetStringField(TEXT("scope"), Run.Live ? TEXT("persistent M2X world; streamed same-time states; independent RGB and label captures") : TEXT("single static opaque mesh per package; one frozen local frame; no dynamics"));
	if (Run.Live)
	{
		Run.Manifest->SetNumberField(TEXT("frame_index"), Run.FrameIndex);
		Run.Manifest->SetStringField(TEXT("snapshot_id"), Run.SnapshotId);
		Run.Manifest->SetNumberField(TEXT("scene_initializations"), Run.SceneInitializations);
	}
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

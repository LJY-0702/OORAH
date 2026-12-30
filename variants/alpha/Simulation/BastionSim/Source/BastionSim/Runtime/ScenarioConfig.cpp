#include "ScenarioConfig.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "HAL/FileManager.h"
#include "Serialization/JsonSerializer.h"

TSharedPtr<FJsonObject> FBastionError::ToJson() const
{
	auto Value = MakeShared<FJsonObject>();
	Value->SetStringField(TEXT("code"), Code);
	Value->SetStringField(TEXT("location"), Location);
	Value->SetStringField(TEXT("message"), Message);
	return Value;
}

bool BastionConfig::ReadJson(const FString& Path, TSharedPtr<FJsonObject>& Result, FBastionError& Error)
{
	FString Text;
	if (!FFileHelper::LoadFileToString(Text, *Path))
	{
		Error = {TEXT("file_unreadable"), Path, TEXT("Cannot read JSON file")};
		return false;
	}
	if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Text), Result) || !Result.IsValid())
	{
		Error = {TEXT("invalid_json"), Path, TEXT("Expected a JSON object")};
		return false;
	}
	return true;
}

namespace
{
	bool VectorField(const TSharedPtr<FJsonObject>& Json, const FString& Key, FVector& Result)
	{
		const TArray<TSharedPtr<FJsonValue>>* Values;
		if (!Json->TryGetArrayField(Key, Values) || Values->Num() != 3) return false;
		double X, Y, Z;
		if (!(*Values)[0]->TryGetNumber(X) || !(*Values)[1]->TryGetNumber(Y) || !(*Values)[2]->TryGetNumber(Z)) return false;
		if (!FMath::IsFinite(X) || !FMath::IsFinite(Y) || !FMath::IsFinite(Z)) return false;
		Result = FVector(X,Y,Z);
		return true;
	}
	bool Pose(const TSharedPtr<FJsonObject>& Json, FTransform& Result)
	{
		FVector Position = FVector::ZeroVector, Rotation = FVector::ZeroVector;
		if (!VectorField(Json, TEXT("position_m"), Position) || !VectorField(Json, TEXT("rotation_deg"), Rotation)) return false;
		// Proof-local axes: X forward, Y right, Z up. Degrees are pitch, yaw, roll.
		Result = FTransform(FRotator(Rotation.X, Rotation.Y, Rotation.Z), Position * 100.0);
		return true;
	}
}

bool BastionConfig::LoadScenario(const FString& Path, FBastionScenario& Result, FBastionError& Error)
{
	TSharedPtr<FJsonObject> Json;
	if (!ReadJson(Path, Json, Error)) return false;
	Result.Definition = Json;
	auto Fail = [&](const FString& Field, const FString& Message) { Error = {TEXT("invalid_scenario"), Path + TEXT("#/") + Field, Message}; return false; };
	double Version, Width, Height;
	if (!Json->TryGetNumberField(TEXT("schema_version"), Version) || Version != 1) return Fail(TEXT("schema_version"), TEXT("Expected version 1"));
	if (!Json->TryGetNumberField(TEXT("width"), Width) || !Json->TryGetNumberField(TEXT("height"), Height)
		|| !FMath::IsFinite(Width) || !FMath::IsFinite(Height)
		|| Width != FMath::FloorToDouble(Width) || Height != FMath::FloorToDouble(Height)
		|| Width < 16 || Width > 2048 || Height < 16 || Height > 2048) return Fail(TEXT("width,height"), TEXT("Integer dimensions must be between 16 and 2048"));
	if (!Json->TryGetNumberField(TEXT("timestamp_s"), Result.TimestampSeconds) || !FMath::IsFinite(Result.TimestampSeconds) || Result.TimestampSeconds < 0) return Fail(TEXT("timestamp_s"), TEXT("Expected finite nonnegative time"));
	const TSharedPtr<FJsonObject>* Camera;
	double Fov;
	if (!Json->TryGetObjectField(TEXT("camera"), Camera) || !Pose(*Camera, Result.Camera)
		|| !(*Camera)->TryGetNumberField(TEXT("horizontal_fov_deg"), Fov) || !FMath::IsFinite(Fov) || Fov <= 1 || Fov >= 170) return Fail(TEXT("camera"), TEXT("Expected finite pose and field of view in (1,170) degrees"));
	Result.Source = Path; Result.Width = int32(Width); Result.Height = int32(Height); Result.HorizontalFov = float(Fov);
	if (Json->HasField(TEXT("light_rotation_deg")) && !VectorField(Json,TEXT("light_rotation_deg"),Result.LightRotationDeg)) return Fail(TEXT("light_rotation_deg"),TEXT("Expected finite pitch/yaw/roll vector"));
	if (Json->HasField(TEXT("render_profile")))
	{
		const TSharedPtr<FJsonObject>* Profile;
		if (!Json->TryGetObjectField(TEXT("render_profile"),Profile)) return Fail(TEXT("render_profile"),TEXT("Expected render profile object"));
		auto Number = [&](const TCHAR* Key, float& Value, double Minimum, double Maximum)
		{
			if (!(*Profile)->HasField(Key)) return true;
			double Parsed;
			if (!(*Profile)->TryGetNumberField(Key,Parsed) || !FMath::IsFinite(Parsed) || Parsed<Minimum || Parsed>Maximum) return false;
			Value=float(Parsed); return true;
		};
		if (!Number(TEXT("exposure_bias_ev"),Result.ExposureBias,-20,20)
			|| !Number(TEXT("sun_intensity"),Result.SunIntensity,0,200000)
			|| !Number(TEXT("moon_intensity"),Result.MoonIntensity,0,200000)
			|| !Number(TEXT("atmosphere_radius_km"),Result.AtmosphereRadiusKm,0.1,10000)) return Fail(TEXT("render_profile"),TEXT("Invalid finite exposure/light/radius value"));
		if ((*Profile)->HasField(TEXT("moon_rotation_deg")) && !VectorField(*Profile,TEXT("moon_rotation_deg"),Result.MoonRotationDeg)) return Fail(TEXT("render_profile/moon_rotation_deg"),TEXT("Expected finite rotation"));
		if ((*Profile)->HasField(TEXT("atmosphere_enabled")) && !(*Profile)->TryGetBoolField(TEXT("atmosphere_enabled"),Result.AtmosphereEnabled)) return Fail(TEXT("render_profile/atmosphere_enabled"),TEXT("Expected boolean"));
		if (Result.AtmosphereEnabled && !VectorField(*Profile,TEXT("atmosphere_center_m"),Result.AtmosphereCenterM)) return Fail(TEXT("render_profile/atmosphere_center_m"),TEXT("Expected observer-relative planet center"));
	}
	const TArray<TSharedPtr<FJsonValue>>* Objects;
	if (!Json->TryGetArrayField(TEXT("objects"), Objects) || Objects->IsEmpty() || Objects->Num() > 255) return Fail(TEXT("objects"), TEXT("Expected 1 to 255 objects"));
	TSet<int32> Ids;
	for (int32 Index = 0; Index < Objects->Num(); ++Index)
	{
		const TSharedPtr<FJsonObject>* Object;
		FBastionObject Definition;
		double Id;
		if (!(*Objects)[Index]->TryGetObject(Object) || !(*Object)->TryGetStringField(TEXT("package"), Definition.PackageFile)
			|| Definition.PackageFile.IsEmpty() || !(*Object)->TryGetNumberField(TEXT("instance_id"), Id) || Id != FMath::FloorToDouble(Id)
			|| Id < 1 || Id > 255 || Ids.Contains(int32(Id)) || !(*Object)->TryGetBoolField(TEXT("required"), Definition.Required) || !Pose(*Object, Definition.Transform)) return Fail(FString::Printf(TEXT("objects/%d"), Index), TEXT("Expected package, unique integer ID 1..255, required flag and finite pose"));
		Definition.InstanceId = int32(Id); Ids.Add(Definition.InstanceId);
		Definition.SceneField = FString::Printf(TEXT("objects/%d"),Index);
		Definition.PackageFile = FPaths::ConvertRelativePathToFull(FPaths::GetPath(Path), Definition.PackageFile);
		Result.Objects.Add(Definition);
	}
	const TArray<TSharedPtr<FJsonValue>>* Backgrounds;
	if (Json->HasField(TEXT("backgrounds")))
	{
		if (!Json->TryGetArrayField(TEXT("backgrounds"),Backgrounds) || Backgrounds->Num()>4) return Fail(TEXT("backgrounds"),TEXT("Expected up to four opaque background packages"));
		for (int32 Index=0; Index<Backgrounds->Num(); ++Index)
		{
			const TSharedPtr<FJsonObject>* Item;
			FBastionObject Definition;
			Definition.SceneField=FString::Printf(TEXT("backgrounds/%d"),Index);
			if (!(*Backgrounds)[Index]->TryGetObject(Item) || !(*Item)->TryGetStringField(TEXT("package"),Definition.PackageFile) || Definition.PackageFile.IsEmpty() || !(*Item)->TryGetBoolField(TEXT("required"),Definition.Required) || !Pose(*Item,Definition.Transform)) return Fail(Definition.SceneField,TEXT("Expected package, required flag and finite pose"));
			Definition.InstanceId=0; // Backgrounds depth-occlude targets but never become target labels.
			Definition.PackageFile=FPaths::ConvertRelativePathToFull(FPaths::GetPath(Path),Definition.PackageFile);
			Result.Objects.Add(Definition);
		}
	}
	return true;
}

bool BastionConfig::LoadFrameSamples(const FString& Path, const FBastionScenario& Scenario, TArray<FBastionFrameSample>& Result, FBastionError& Error)
{
	if (IFileManager::Get().FileSize(*Path) > 4 * 1024 * 1024)
	{
		Error = {TEXT("samples_too_large"), Path, TEXT("Maximum continuous sample input is 4 MiB")};
		return false;
	}
	TArray<FString> Lines;
	if (!FFileHelper::LoadFileToStringArray(Lines, *Path) || Lines.IsEmpty() || Lines.Num() > 36000)
	{
		Error = {TEXT("samples_unreadable"), Path, TEXT("Expected 1 to 36000 JSONL frame samples")};
		return false;
	}
	TSet<int32> ExpectedIds;
	for (const auto& Object : Scenario.Objects) if (Object.InstanceId > 0) ExpectedIds.Add(Object.InstanceId);
	if (ExpectedIds.IsEmpty())
	{
		Error = {TEXT("invalid_samples"), Path, TEXT("Continuous samples require at least one labelled target")};
		return false;
	}
	Result.Reset();
	double PreviousTimestamp = -1;
	for (int32 Index = 0; Index < Lines.Num(); ++Index)
	{
		const FString Location = FString::Printf(TEXT("%s#line=%d"), *Path, Index + 1);
		TSharedPtr<FJsonObject> Json;
		if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Lines[Index]), Json) || !Json.IsValid())
		{
			Error = {TEXT("invalid_sample"), Location, TEXT("Expected one JSON object per line")};
			return false;
		}
		double FrameValue = -1, Timestamp = -1, Fov = 60;
		if (!Json->TryGetNumberField(TEXT("frame_index"), FrameValue) || FrameValue != Index
			|| !Json->TryGetNumberField(TEXT("timestamp_s"), Timestamp) || !FMath::IsFinite(Timestamp)
			|| Timestamp < 0 || Timestamp <= PreviousTimestamp)
		{
			Error = {TEXT("invalid_sample_time"), Location, TEXT("Frame indices must be consecutive and timestamps finite, nonnegative, and increasing")};
			return false;
		}
		FBastionFrameSample Sample;
		Sample.FrameIndex = Index;
		Sample.TimestampSeconds = Timestamp;
		const TSharedPtr<FJsonObject>* Camera;
		if (!Json->TryGetObjectField(TEXT("camera"), Camera) || !Pose(*Camera, Sample.Camera)
			|| !(*Camera)->TryGetNumberField(TEXT("horizontal_fov_deg"), Fov)
			|| !FMath::IsFinite(Fov) || Fov <= 1 || Fov >= 170)
		{
			Error = {TEXT("invalid_sample_camera"), Location + TEXT("/camera"), TEXT("Expected finite camera pose and field of view in (1,170) degrees")};
			return false;
		}
		Sample.HorizontalFov = float(Fov);
		const TArray<TSharedPtr<FJsonValue>>* Objects;
		if (!Json->TryGetArrayField(TEXT("objects"), Objects))
		{
			Error = {TEXT("invalid_sample_objects"), Location + TEXT("/objects"), TEXT("Expected target states")};
			return false;
		}
		for (int32 ObjectIndex = 0; ObjectIndex < Objects->Num(); ++ObjectIndex)
		{
			const TSharedPtr<FJsonObject>* Object;
			double IdValue = 0;
			FTransform Transform;
			if (!(*Objects)[ObjectIndex]->TryGetObject(Object) || !(*Object)->TryGetNumberField(TEXT("instance_id"), IdValue)
				|| IdValue != FMath::FloorToDouble(IdValue) || !ExpectedIds.Contains(int32(IdValue))
				|| !Pose(*Object, Transform) || Sample.ObjectTransforms.Contains(int32(IdValue)))
			{
				Error = {TEXT("invalid_sample_object"), FString::Printf(TEXT("%s/objects/%d"), *Location, ObjectIndex), TEXT("Expected one finite pose for each declared target ID")};
				return false;
			}
			Sample.ObjectTransforms.Add(int32(IdValue), Transform);
		}
		if (Sample.ObjectTransforms.Num() != ExpectedIds.Num())
		{
			Error = {TEXT("sample_object_ids_mismatch"), Location + TEXT("/objects"), TEXT("Every declared target must have exactly one pose")};
			return false;
		}
		Result.Add(MoveTemp(Sample));
		PreviousTimestamp = Timestamp;
	}
	return true;
}

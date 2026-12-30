#pragma once

#include "CoreMinimal.h"
#include "Dom/JsonObject.h"

class UStaticMeshComponent;
struct FBastionRenderSession;

struct FBastionError
{
	FString Code, Location, Message;
	TSharedPtr<FJsonObject> ToJson() const;
};

struct FBastionObject
{
	FString PackageFile;
	FString SceneField;
	int32 InstanceId = 0;
	bool Required = true;
	FTransform Transform = FTransform::Identity;
};

struct FBastionScenario
{
	FString Source;
	TSharedPtr<FJsonObject> Definition;
	int32 Width = 512, Height = 512;
	double TimestampSeconds = 0;
	float HorizontalFov = 60;
	FTransform Camera = FTransform::Identity;
	FVector LightRotationDeg = FVector(-35,-30,0);
	float ExposureBias = 3, SunIntensity = 5, MoonIntensity = 0;
	FVector MoonRotationDeg = FVector::ZeroVector, AtmosphereCenterM = FVector::ZeroVector;
	bool AtmosphereEnabled = false;
	float AtmosphereRadiusKm = 6378.137f;
	TArray<FBastionObject> Objects;
};

struct FBastionFrameSample
{
	int32 FrameIndex = 0;
	double TimestampSeconds = 0;
	FTransform Camera = FTransform::Identity;
	float HorizontalFov = 60;
	TMap<int32, FTransform> ObjectTransforms;
};

struct FBastionLoadedObject
{
	int32 InstanceId = 0;
	TArray<UStaticMeshComponent*> Meshes;
	TSharedPtr<FJsonObject> Provenance;
};

struct FBastionRun
{
	TSharedPtr<FBastionRenderSession> RenderSession;
	FString Output;
	FBastionScenario Scenario;
	TArray<FBastionLoadedObject> Loaded;
	TArray<FBastionError> Errors;
	TSharedPtr<FJsonObject> Manifest = MakeShared<FJsonObject>();
	bool RequiredFailure = false;
	bool Continuous = false;
	int32 ExpectedFrames = 0;
	int32 CompletedFrames = 0;
};

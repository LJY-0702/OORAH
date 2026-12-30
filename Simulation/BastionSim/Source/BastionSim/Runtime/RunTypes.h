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

struct FBastionEarthLight
{
	FVector RotationDeg = FVector::ZeroVector;
	float Intensity = 0;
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
	float FilmToe = 0.55f;
	FString TargetShadowMode = TEXT("none");
	bool DiagnosticLinearHdr = false;
	TArray<FBastionEarthLight> EarthLights;
	FVector MoonRotationDeg = FVector::ZeroVector, AtmosphereCenterM = FVector::ZeroVector;
	bool AtmosphereEnabled = false;
	float AtmosphereRadiusKm = 6378.137f;
	TArray<FBastionObject> Objects;
};

struct FBastionLoadedObject
{
	FString SceneField;
	int32 InstanceId = 0;
	TArray<UStaticMeshComponent*> Meshes;
	TSharedPtr<FJsonObject> Provenance;
};

// Sensor mode (V2-13): one supersampled off-axis view of a resolved target or observer satellite, in pixels of the full image.
struct FBastionSensorTile
{
    int32 Label = 0, X0 = 0, Y0 = 0, Size = 0, Samples = 0;
};

struct FBastionRun
{
    // Sensor mode: linear HDR read-back of resolved bodies only; stars, the Sun and unresolved bodies are never drawn.
    bool SensorMode = false, SensorBodies = false;
    TSet<FString> SensorHidden;
    TMap<FString, int32> SensorObservers; // scene field -> label of every observer satellite, after the labels of the targets
    TArray<FBastionSensorTile> SensorTiles;
    bool AsyncCapture = false;
    int32 AsyncCapacity = 128;
    FString AsyncRoot, AsyncMetadata, HiddenSceneField;
	bool Live = false;
	int32 SceneInitializations = 0;
	int32 FrameIndex = 0;
	FString SnapshotId;
	TSharedPtr<FBastionRenderSession> RenderSession;
	FString Output;
	FBastionScenario Scenario;
	TArray<FBastionLoadedObject> Loaded;
	TArray<FBastionError> Errors;
	TSharedPtr<FJsonObject> Manifest = MakeShared<FJsonObject>();
	bool RequiredFailure = false;
};

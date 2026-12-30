#include "PackageLoader.h"
#include "ScenarioConfig.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/World.h"
#include "Engine/StaticMesh.h"
#include "UObject/StrongObjectPtr.h"
#include "GameFramework/Actor.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Misc/SecureHash.h"
#include "HAL/FileManager.h"
#include "Serialization/JsonSerializer.h"
#include "glTFRuntimeAsset.h"
#include "glTFRuntimeFunctionLibrary.h"

namespace
{
	struct FCachedMesh
	{
		TStrongObjectPtr<UStaticMesh> Mesh;
		int64 Size = 0, Timestamp = 0, LastUse = 0;
		FString AssetSha1;
	};
	TMap<FString,FCachedMesh> MeshCache;
	int64 CacheClock = 0;
	bool SupportedGlb(const TArray<uint8>& Bytes, FString& Reason)
	{
		auto Word = [&](int32 Offset) { uint32 Value; FMemory::Memcpy(&Value, Bytes.GetData() + Offset, 4); return Value; };
		if (Bytes.Num() < 20 || Word(0) != 0x46546c67 || Word(4) != 2 || Word(8) != uint32(Bytes.Num()) || Word(16) != 0x4e4f534a || Word(12) > uint32(Bytes.Num()-20)) { Reason = TEXT("Invalid GLB v2 header or JSON chunk"); return false; }
		FUTF8ToTCHAR Converted(reinterpret_cast<const ANSICHAR*>(Bytes.GetData()+20), int32(Word(12)));
		FString Text(Converted.Length(), Converted.Get());
		TSharedPtr<FJsonObject> Json;
		if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Text), Json)) { Reason = TEXT("Invalid GLB JSON"); return false; }
		for (const FString Key : {TEXT("buffers"), TEXT("images")})
		{
			const TArray<TSharedPtr<FJsonValue>>* Values;
			if (Json->TryGetArrayField(Key, Values)) for (const auto& Value : *Values)
			{
				const TSharedPtr<FJsonObject>* Item;
				if (!Value->TryGetObject(Item) || (*Item)->HasField(TEXT("uri"))) { Reason = TEXT("External or URI resources are not supported; embed all data in GLB"); return false; }
			}
		}
		for (const FString Key : {TEXT("skins"), TEXT("animations")})
		{
			const TArray<TSharedPtr<FJsonValue>>* Values;
			if (Json->TryGetArrayField(Key, Values) && !Values->IsEmpty()) { Reason = TEXT("Skins and animations are outside this static proof"); return false; }
		}
		const TArray<TSharedPtr<FJsonValue>>* Materials;
		if (Json->TryGetArrayField(TEXT("materials"), Materials)) for (const auto& Value : *Materials)
		{
			const TSharedPtr<FJsonObject>* Material;
			if (!Value->TryGetObject(Material)) { Reason = TEXT("Invalid material"); return false; }
			FString Mode; bool TwoSided = false;
			(*Material)->TryGetBoolField(TEXT("doubleSided"), TwoSided);
			if (((*Material)->TryGetStringField(TEXT("alphaMode"), Mode) && Mode != TEXT("OPAQUE")) || TwoSided) { Reason = TEXT("Proof supports opaque single-sided materials only"); return false; }
		}
		const TArray<TSharedPtr<FJsonValue>>* Nodes;
		if (Json->TryGetArrayField(TEXT("nodes"), Nodes)) for (const auto& Value : *Nodes)
		{
			const TSharedPtr<FJsonObject>* Node;
			if (!Value->TryGetObject(Node) || (*Node)->HasField(TEXT("matrix")) || (*Node)->HasField(TEXT("translation")) || (*Node)->HasField(TEXT("rotation")) || (*Node)->HasField(TEXT("scale"))) { Reason = TEXT("Bake node transforms into mesh vertices for this proof"); return false; }
		}
		return true;
	}
	bool LoadOne(UWorld* World, const FBastionObject& Object, FBastionLoadedObject& Loaded, FBastionError& Error)
	{
		TSharedPtr<FJsonObject> Json;
		if (!BastionConfig::ReadJson(Object.PackageFile, Json, Error)) return false;
		auto Fail = [&](const FString& Code, const FString& Field, const FString& Message) { Error = {Code, Object.PackageFile + TEXT("#/") + Field, Message}; return false; };
		double Version, MeshIndex;
		FString Id, AssetFile, License;
		if (!Json->TryGetNumberField(TEXT("schema_version"), Version) || Version != 1
			|| !Json->TryGetStringField(TEXT("id"), Id) || Id.IsEmpty()
			|| !Json->TryGetStringField(TEXT("license"), License) || License.IsEmpty()
			|| !Json->TryGetStringField(TEXT("asset"), AssetFile) || AssetFile.IsEmpty()
			|| !Json->TryGetNumberField(TEXT("mesh_index"), MeshIndex) || MeshIndex < 0 || MeshIndex > 4096 || MeshIndex != FMath::FloorToDouble(MeshIndex)) return Fail(TEXT("invalid_package"), TEXT(""), TEXT("Expected version 1, id, license, asset, integer mesh_index"));
		const FString Root = FPaths::ConvertRelativePathToFull(FPaths::GetPath(Object.PackageFile));
		FString AssetPath = FPaths::ConvertRelativePathToFull(Root, AssetFile);
		FPaths::CollapseRelativeDirectories(AssetPath);
		if (!FPaths::IsRelative(AssetFile) || !AssetPath.StartsWith(Root + TEXT("/")) || FPaths::GetExtension(AssetPath).ToLower() != TEXT("glb")) return Fail(TEXT("invalid_asset_path"), TEXT("asset"), TEXT("Asset must be a GLB inside its package folder"));
		TArray<uint8> Bytes;
		const int64 Size = IFileManager::Get().FileSize(*AssetPath);
		if (Size < 20 || Size > 64 * 1024 * 1024) return Fail(TEXT("asset_unreadable"), TEXT("asset"), TEXT("GLB must be readable and between 20 bytes and 64 MiB"));
		const int64 Timestamp = IFileManager::Get().GetTimeStamp(*AssetPath).GetTicks();
		const FString CacheKey = AssetPath+TEXT("#")+FString::FromInt(int32(MeshIndex));
		auto* Cached = MeshCache.Find(CacheKey);
		const bool Reused = Cached && Cached->Size==Size && Cached->Timestamp==Timestamp && Cached->Mesh.IsValid();
		if (!Reused)
		{
			if (!FFileHelper::LoadFileToArray(Bytes,*AssetPath)) return Fail(TEXT("asset_unreadable"),TEXT("asset"),TEXT("Cannot read GLB"));
			FString Reason;
			if (!SupportedGlb(Bytes,Reason)) return Fail(TEXT("unsupported_glb"),TEXT("asset"),Reason);
			FglTFRuntimeConfig Config; Config.SceneScale=100.0f;
			UglTFRuntimeAsset* Asset = UglTFRuntimeFunctionLibrary::glTFLoadAssetFromFilename(AssetPath,false,Config);
			if (!Asset) return Fail(TEXT("glb_parse_failed"),TEXT("asset"),TEXT("glTFRuntime rejected the GLB"));
			FglTFRuntimeStaticMeshConfig MeshConfig; MeshConfig.Outer=GetTransientPackage();
			UStaticMesh* StaticMesh=Asset->LoadStaticMesh(int32(MeshIndex),MeshConfig);
			if (!StaticMesh) return Fail(TEXT("mesh_load_failed"),TEXT("mesh_index"),FString::Join(Asset->GetErrors(),TEXT("; ")));
			if (MeshCache.Num()>=16 && !MeshCache.Contains(CacheKey))
			{
				FString Oldest; int64 Age=MAX_int64;
				for (const auto& Entry:MeshCache) if (Entry.Value.LastUse<Age) { Age=Entry.Value.LastUse; Oldest=Entry.Key; }
				MeshCache.Remove(Oldest);
			}
			auto& Entry=MeshCache.FindOrAdd(CacheKey); Entry.Mesh.Reset(StaticMesh);
			Entry.Size=Size; Entry.Timestamp=Timestamp; Entry.AssetSha1=FSHA1::HashBuffer(Bytes.GetData(),Bytes.Num()).ToString();
			Cached=&Entry;
		}
		Cached->LastUse=++CacheClock;
		AActor* Actor = World->SpawnActor<AActor>();
		UStaticMeshComponent* Mesh = NewObject<UStaticMeshComponent>(Actor);
		Actor->SetRootComponent(Mesh); Actor->AddInstanceComponent(Mesh);
		Mesh->SetStaticMesh(Cached->Mesh.Get()); Mesh->SetMobility(EComponentMobility::Movable);
		Mesh->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		Mesh->RegisterComponent(); Actor->SetActorTransform(Object.Transform);
		Loaded.InstanceId = Object.InstanceId; Loaded.Meshes.Add(Mesh);
		Loaded.Provenance = MakeShared<FJsonObject>();
		Loaded.Provenance->SetStringField(TEXT("package_id"), Id);
		Loaded.Provenance->SetStringField(TEXT("package_file"), Object.PackageFile);
		Loaded.Provenance->SetStringField(TEXT("license"), License);
		Loaded.Provenance->SetNumberField(TEXT("instance_id"), Object.InstanceId);
		Loaded.Provenance->SetStringField(TEXT("asset_sha1"), Cached->AssetSha1);
		Loaded.Provenance->SetBoolField(TEXT("mesh_cache_reused"),Reused);
		return true;
	}
}

void BastionPackages::Load(UWorld* World, FBastionRun& Run)
{
	for (int32 Index = 0; Index < Run.Scenario.Objects.Num(); ++Index)
	{
		const auto& Object = Run.Scenario.Objects[Index];
		FBastionLoadedObject Loaded;
		FBastionError Error;
		if (LoadOne(World, Object, Loaded, Error)) Run.Loaded.Add(MoveTemp(Loaded));
		else
		{
			Error.Message = FString::Printf(TEXT("instance_id=%d; scenario %s; %s"), Object.InstanceId, *Object.SceneField, *Error.Message);
			Run.Errors.Add(Error); Run.RequiredFailure |= Object.Required;
		}
	}
}

void BastionPackages::ApplyTransforms(FBastionRun& Run)
{
	for (const auto& Loaded : Run.Loaded)
	{
		if (Loaded.InstanceId == 0 || Loaded.Meshes.IsEmpty()) continue;
		const FBastionObject* Definition = Run.Scenario.Objects.FindByPredicate([&](const FBastionObject& Candidate)
		{
			return Candidate.InstanceId == Loaded.InstanceId;
		});
		if (Definition && IsValid(Loaded.Meshes[0]) && IsValid(Loaded.Meshes[0]->GetOwner()))
			Loaded.Meshes[0]->GetOwner()->SetActorTransform(Definition->Transform);
	}
}

void BastionPackages::Clear(FBastionRun& Run)
{
	for (const auto& Object : Run.Loaded) for (auto* Mesh : Object.Meshes) if (IsValid(Mesh)) Mesh->GetOwner()->Destroy();
	Run.Loaded.Empty();
}

void BastionPackages::ClearCache()
{
	MeshCache.Empty(); CacheClock=0;
}

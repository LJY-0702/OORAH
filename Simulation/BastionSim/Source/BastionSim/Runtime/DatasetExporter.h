#pragma once
#include "RunTypes.h"

namespace BastionExport
{
	bool Begin(FBastionRun& Run);
	bool SavePng(const FString& Path, int32 Width, int32 Height, const TArray<FColor>& Pixels);
	bool SavePfm(const FString& Path, int32 Width, int32 Height, const TArray<FLinearColor>& Pixels);
	bool Finish(FBastionRun& Run, bool Captured);
}

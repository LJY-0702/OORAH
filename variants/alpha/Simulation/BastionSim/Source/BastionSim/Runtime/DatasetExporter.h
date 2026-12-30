#pragma once
#include "RunTypes.h"

namespace BastionExport
{
	bool Begin(FBastionRun& Run);
	bool BeginContinuous(FBastionRun& Run, int32 ExpectedFrames);
	bool SavePng(const FString& Path, int32 Width, int32 Height, const TArray<FColor>& Pixels);
	bool WriteContinuousFrame(FBastionRun& Run, int32 FrameIndex, const TMap<int32, int32>& VisiblePixelCounts, bool PaletteValid);
	bool FinishContinuous(FBastionRun& Run, bool Captured);
	bool Finish(FBastionRun& Run, bool Captured);
}

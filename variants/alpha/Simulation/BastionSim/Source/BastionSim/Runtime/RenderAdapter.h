#pragma once
#include "RunTypes.h"
class UWorld;

namespace BastionRender
{
	enum class EResult { Pending, Succeeded, Failed };
	EResult CaptureStep(UWorld* World, FBastionRun& Run);
	EResult CaptureContinuousStep(UWorld* World, FBastionRun& Run);
}

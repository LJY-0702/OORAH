#pragma once
#include "RunTypes.h"
class UWorld;

namespace BastionRender
{
	enum class EResult { Pending, Succeeded, Failed };
	EResult CaptureStep(UWorld* World, FBastionRun& Run);
	EResult CapturePersistent(UWorld* World, FBastionRun& Run);
    bool PollAsync(FBastionRun& Run, bool& Idle);
    void AsyncQueueCounts(const FBastionRun& Run, int32& Readbacks, int32& Writes);
}

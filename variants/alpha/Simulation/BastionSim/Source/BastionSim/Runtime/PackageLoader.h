#pragma once
#include "RunTypes.h"
class UWorld;

namespace BastionPackages
{
	void Load(UWorld* World, FBastionRun& Run);
	void ApplyTransforms(FBastionRun& Run);
	void Clear(FBastionRun& Run);
	void ClearCache();
}

#pragma once
#include "RunTypes.h"

namespace BastionConfig
{
	bool ReadJson(const FString& Path, TSharedPtr<FJsonObject>& Result, FBastionError& Error);
	bool LoadScenario(const FString& Path, FBastionScenario& Result, FBastionError& Error);
	bool LoadFrameSamples(const FString& Path, const FBastionScenario& Scenario, TArray<FBastionFrameSample>& Result, FBastionError& Error);
}

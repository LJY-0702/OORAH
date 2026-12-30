#!/usr/bin/env bash
# Builds the phone app without Gradle or any download. Needs ANDROID_HOME (platform, build-tools), an NDK, CMake and a JDK, as on the
# ubuntu runner of GitHub Actions (.github/workflows/phone-app.yml).
#     Simulation/phone/build_apk.sh <output folder>
# Result: bastion-phone-protocol-<N>.apk; N must be the protocol of the laptop program. PHONE_COMMIT: what the screen shows, default HEAD.
set -euo pipefail
out=$(mkdir -p "$1" && cd "$1" && pwd)
cd "$(dirname "$0")"
platform=$(ls -d "$ANDROID_HOME"/platforms/android-[0-9][0-9] | sort -V | tail -1)
tools=$(ls -d "$ANDROID_HOME"/build-tools/[0-9]* | grep -v rc | sort -V | tail -1)
ndk=${ANDROID_NDK_HOME:-$(ls -d "$ANDROID_HOME"/ndk/* | sort -V | tail -1)}
echo "platform $platform, tools $tools, ndk $ndk"

for abi in arm64-v8a x86_64; do     # the phone; the emulator
    cmake -S native -B "$out/$abi" -DCMAKE_BUILD_TYPE=Release -DCMAKE_TOOLCHAIN_FILE="$ndk/build/cmake/android.toolchain.cmake" \
        -DANDROID_ABI="$abi" -DANDROID_PLATFORM=android-29 -DANDROID_STL=c++_static
    cmake --build "$out/$abi" --parallel
    mkdir -p "$out/apk/lib/$abi"
    cp "$out/$abi/libphone.so" "$out/$abi/core/libbastion_od.so" "$out/apk/lib/$abi/"
done

mkdir -p "$out/classes"
javac -Xlint:all,-options -source 11 -target 11 -encoding UTF-8 -classpath "$platform/android.jar" -d "$out/classes" java/org/bastion/phone/*.java
"$tools/d8" --release --min-api 29 --lib "$platform/android.jar" --output "$out/apk" "$out"/classes/org/bastion/phone/*.class

protocol=$(sed -n 's/.*PROTOCOL = "bastion.phone-link\/\([0-9]*\)".*/\1/p' java/org/bastion/phone/Server.java)
[ -n "$protocol" ] || { echo "no protocol in Server.java"; exit 1; }
commit=${PHONE_COMMIT:-$(git rev-parse HEAD)}
apk=$out/bastion-phone-protocol-$protocol.apk
"$tools/aapt2" link -I "$platform/android.jar" --manifest AndroidManifest.xml --min-sdk-version 29 --target-sdk-version 34 \
    --version-code 1 --version-name "協定 $protocol，${commit:0:7}" -o "$out/plain.apk"
(cd "$out/apk" && zip -q -r ../plain.apk classes.dex lib)
"$tools/zipalign" -f -p 4 "$out/plain.apk" "$out/aligned.apk"
# A key of this build only: a newer build does not install over an older one, so the instructions uninstall first.
rm -f "$out/key"
keytool -genkeypair -keystore "$out/key" -storepass android -alias app -keyalg RSA -keysize 2048 -validity 10000 -dname CN=BASTION
"$tools/apksigner" sign --ks "$out/key" --ks-pass pass:android --out "$apk" "$out/aligned.apk"
"$tools/apksigner" verify --print-certs "$apk"
ls -l "$apk"
if [ -n "${GITHUB_OUTPUT:-}" ]; then echo "name=$(basename "$apk" .apk)" >> "$GITHUB_OUTPUT"; fi

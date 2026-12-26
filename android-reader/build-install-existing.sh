#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
ANDROID_SDK="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-${HOME}/Android/Sdk}}"

if [[ ! -x "${ANDROID_SDK}/platform-tools/adb" ]]; then
  printf 'Android SDK platform-tools not found at %s\n' "${ANDROID_SDK}" >&2
  exit 1
fi

if [[ ! -f "${PROJECT_ROOT}/reader_site/index.html" || ! -f "${PROJECT_ROOT}/reader_site/offline.js" ]]; then
  printf 'Existing reader site assets were not found in %s/reader_site\n' "${PROJECT_ROOT}" >&2
  printf 'Export the reader site first with: python3 build_reader_site.py\n' >&2
  exit 1
fi

if [[ -z "${JAVA_HOME:-}" || ! -x "${JAVA_HOME}/bin/javac" ]]; then
  JAVA_HOME=""
  for candidate in "${HOME}"/.gradle/jdks/* /usr/lib/jvm/* /opt/android-studio/jbr; do
    if [[ -x "${candidate}/bin/java" && -x "${candidate}/bin/javac" ]]; then
      JAVA_HOME="${candidate}"
      break
    fi
  done
fi
if [[ -z "${JAVA_HOME}" || ! -x "${JAVA_HOME}/bin/javac" ]]; then
  printf 'A full JDK is required (java and javac). Set JAVA_HOME to its installation.\n' >&2
  exit 1
fi

printf 'sdk.dir=%s\n' "${ANDROID_SDK}" > "${PROJECT_ROOT}/android-reader/local.properties"
export JAVA_HOME
export ANDROID_HOME="${ANDROID_SDK}"
export ANDROID_SDK_ROOT="${ANDROID_SDK}"
export PATH="${JAVA_HOME}/bin:${ANDROID_SDK}/platform-tools:${PATH}"

printf 'Using JDK at %s\n' "${JAVA_HOME}"
printf 'Building and installing with existing reader assets in %s/reader_site\n' "${PROJECT_ROOT}"
cd "${PROJECT_ROOT}/android-reader"
./gradlew installDebug

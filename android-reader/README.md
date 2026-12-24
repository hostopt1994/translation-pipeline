# Scripture Reader for Android

The Android app packages the static reader site in its assets and has no
`INTERNET` permission. It is usable on first launch without a network
connection. Content updates arrive with a new app build.

From the repository root, export the reader before building:

```sh
python3 build_reader_site.py
cd android-reader
./gradlew assembleDebug
```

The debug APK is written to
`android-reader/app/build/outputs/apk/debug/app-debug.apk`.

To regenerate the static reader, build the debug app, and install it on a
connected device in one command, run from the repository root:

```sh
./android-reader/build-install.sh
```

The script uses `ANDROID_SDK_ROOT`, then `ANDROID_HOME`, then
`$HOME/Android/Sdk`. It keeps a valid `JAVA_HOME`, or selects an installed full
JDK (including a Gradle-cached JDK); the system Java runtime alone is not
enough. It writes the matching `android-reader/local.properties` file, which
Git ignores.

The same `reader_site/` directory can be hosted as a static website. It has no
translation-service route or link.

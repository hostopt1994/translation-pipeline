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

The same `reader_site/` directory can be hosted as a static website. It has no
translation-service route or link.

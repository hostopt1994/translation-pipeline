plugins {
    id("com.android.application")
}

dependencies {
    implementation("com.google.android.gms:play-services-auth:22.0.0")
}

android {
    namespace = "org.translationpipeline.reader"
    compileSdk = 37

    defaultConfig {
        applicationId = "org.translationpipeline.reader"
        minSdk = 24
        targetSdk = 35
        versionCode = 1
        versionName = "1.0"
    }

    sourceSets["main"].assets.srcDir("../../reader_site")
}

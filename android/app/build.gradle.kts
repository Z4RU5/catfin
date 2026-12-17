import java.util.Properties

plugins {
    id("com.android.application")
}

// local.properties (not in git): catfin.server=https://your-server:8446 is filled in as the address; without it the app asks
val local = Properties().apply { rootProject.file("local.properties").takeIf { it.exists() }?.inputStream()?.use { load(it) } }

android {
    namespace = "io.github.z4ru5.catfin"
    compileSdk {
        version = release(37) { minorApiLevel = 2 }
    }

    defaultConfig {
        applicationId = "io.github.z4ru5.catfin"
        minSdk = 31
        targetSdk = 34
        versionCode = (findProperty("catfinBuild") as String?)?.toInt() ?: 1  // (release.ps1 counts up)
        versionName = "1.0"
        buildConfigField("String", "SERVER", "\"${local.getProperty("catfin.server", "")}\"")
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildTypes {
        // signed with this computer's debug key, so no password lives in any file: an update installs over the app only when
        // it was built with the same key
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "keep.pro")
            signingConfig = signingConfigs.getByName("debug")
        }
    }
    buildFeatures {
        buildConfig = true
    }
    testOptions {
        unitTests.isReturnDefaultValues = true
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.19.1")
    implementation("androidx.media3:media3-exoplayer:1.11.1")
    implementation("androidx.media3:media3-session:1.11.1")
    implementation("androidx.work:work-runtime-ktx:2.12.0")
    testImplementation("junit:junit:4.13.2")
}

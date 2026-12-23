import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
}

// Release signing: keystore.properties says which key (never committed; tools/make-release-key.ps1 makes both).
// Its password comes from ZIRP_KIOSK_KEY_PASSWORD, which tools/build-release.ps1 sets; an older file may still hold it.
val signingProps = Properties().apply {
    val f = rootProject.file("keystore.properties")
    if (f.isFile) f.inputStream().use { load(it) }
}
val signingPassword: String? = System.getenv("ZIRP_KIOSK_KEY_PASSWORD")?.takeIf { it.isNotEmpty() }
    ?: signingProps.getProperty("storePassword")
val canSign = signingProps.getProperty("storeFile") != null && signingPassword != null

android {
    namespace = "com.zirp.kiosk"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.zirp.kiosk"
        minSdk = 25            // the kiosk board runs Android 7.1
        targetSdk = 34
        versionCode = 7
        versionName = "0.4.0"
    }

    signingConfigs {
        if (canSign) {
            create("release") {
                storeFile = rootProject.file(signingProps.getProperty("storeFile"))
                storePassword = signingPassword
                keyAlias = signingProps.getProperty("keyAlias")
                keyPassword = signingProps.getProperty("keyPassword") ?: signingPassword
            }
        }
    }

    buildTypes {
        release {
            // R8 drops unused code; names stay readable, see proguard-rules.pro.
            isMinifyEnabled = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            // One key forever, kept off the site PCs (architecture doc). Without it the build stops, see below.
            signingConfig = signingConfigs.findByName("release")
        }
    }

    buildFeatures {
        viewBinding = true
        buildConfig = true
    }

    packaging {
        resources { excludes += "/META-INF/{AL2.0,LGPL2.1}" }
    }
}

kotlin { jvmToolchain(17) }

// An unsigned release APK installs nowhere: say so before building one, not on a kiosk.
gradle.taskGraph.whenReady {
    val packagesRelease = allTasks.any { it.project == project && it.name in setOf("packageRelease", "packageReleaseBundle") }
    if (packagesRelease && !canSign) {
        throw GradleException(
            "A release build needs the release key. Make it once with tools/make-release-key.ps1, " +
                "then build with tools/build-release.ps1 (it asks for the key's password).",
        )
    }
}

dependencies {
    implementation(project(":flow"))
    implementation(project(":journal"))
    implementation(project(":hal-vendor"))
    implementation(libs.androidx.appcompat)
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.ktx)
    implementation(libs.androidx.lifecycle.viewmodel.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.kotlinx.coroutines.android)
    // The kiosk's own camera: QR scanning without a scanner, and the photo sent with a help call.
    implementation(libs.camerax.core)
    implementation(libs.camerax.camera2)
    implementation(libs.camerax.lifecycle)
    implementation(libs.camerax.view)
    implementation(libs.zxing.core)
}

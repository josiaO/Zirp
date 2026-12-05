plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.kotlin.android)
}

android {
    namespace = "com.zirp.kiosk.hal.vendor"
    compileSdk = 34
    defaultConfig { minSdk = 25 }
}

kotlin { jvmToolchain(17) }

dependencies {
    api(project(":hal"))
    implementation(libs.kotlinx.coroutines.android)
    implementation(libs.usb.serial)
    testImplementation(libs.junit)
}

plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.ksp)
}

android {
    namespace = "com.zirp.kiosk.journal"
    compileSdk = 34
    defaultConfig { minSdk = 25 }
}

kotlin { jvmToolchain(17) }

// Schema history, so every future journal migration can be reviewed and tested.
ksp { arg("room.schemaLocation", "$projectDir/schemas") }

dependencies {
    api(project(":flow"))
    implementation(libs.room.runtime)
    implementation(libs.room.ktx)
    ksp(libs.room.compiler)
    implementation(libs.kotlinx.coroutines.android)
}

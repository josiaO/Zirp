plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin { jvmToolchain(17) }

dependencies {
    api(project(":api"))
    api(project(":hal"))
    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
}

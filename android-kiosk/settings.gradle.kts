pluginManagement {
    repositories {
        google {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral()
        gradlePluginPortal()
    }
}

plugins {
    // Downloads a JDK 17 toolchain if the build machine has none.
    id("org.gradle.toolchains.foojay-resolver-convention") version "0.8.0"
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        // usb-serial-for-android (validator over its FTDI USB interface) is published on JitPack only.
        maven("https://jitpack.io") {
            content { includeGroup("com.github.mik3y") }
        }
    }
}

rootProject.name = "zirp-android-kiosk"

include(
    ":app",            // Android UI, lock task, setup, wiring
    ":flow",           // kiosk flow + cash state machine (pure Kotlin, JVM tests)
    ":api",            // Site Service /kiosk/v1 client and contract models
    ":journal",        // durable local cash journal (Room)
    ":hal",            // hardware interfaces + simulators
    ":hal-vendor",     // real drivers: ITL eSSP validator, ESC/POS printer, serial transports
    ":contract-tests", // the documented JSON examples must decode
)

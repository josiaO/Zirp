plugins {
    alias(libs.plugins.kotlin.jvm)
    alias(libs.plugins.kotlin.serialization)
}

kotlin { jvmToolchain(17) }

dependencies {
    testImplementation(project(":api"))
    testImplementation(libs.junit)
}

// The examples live in the server repo's contract doc; the tests read it in place so the two cannot drift.
tasks.test {
    inputs.dir(rootProject.file("app/src/main"))        // AppSourceTest reads the app's own files
    systemProperty("kiosk.root", rootDir.absolutePath)
    val doc = rootProject.file("../docs/architecture/payment-api-contracts.md")
    inputs.file(doc)
    systemProperty("contractDoc", doc.absolutePath)
}

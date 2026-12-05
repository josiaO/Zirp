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
    val doc = rootProject.file("../docs/architecture/payment-api-contracts.md")
    inputs.file(doc)
    systemProperty("contractDoc", doc.absolutePath)
}

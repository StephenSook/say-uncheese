plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

// The API base URL comes from -Puncheese.apiBaseUrl at build time. Without it the app points at a
// reserved .invalid host, so a build never talks to a server nobody chose.
val apiBaseUrl: String =
    providers.gradleProperty("uncheese.apiBaseUrl").orNull ?: "https://say-uncheese.invalid"

// The launcher needs the title before Kotlin runs. Read it from `object app` only: other
// objects (the receipt) have their own `title`.
val words = file("src/main/java/app/sayuncheese/android/ui/Words.kt").readText()
val appTitle = Regex("""object app \{[^}]*?const val title = "([^"]+)"""")
    .findAll(words).single().groupValues[1]

android {
    namespace = "app.sayuncheese.android"
    compileSdk = 37

    defaultConfig {
        applicationId = "app.sayuncheese.android"
        minSdk = 26
        targetSdk = 37
        versionCode = 1
        versionName = "0.1.0"
        manifestPlaceholders["appTitle"] = appTitle
        buildConfigField("String", "API_BASE_URL", "\"$apiBaseUrl\"")
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    testOptions {
        unitTests.isIncludeAndroidResources = true
        unitTests.isReturnDefaultValues = false
        // Unit tests read the shared design tokens and API fixtures from the repo root.
        unitTests.all { it.systemProperty("uncheese.repoRoot", rootProject.projectDir.parentFile.absolutePath) }
    }
}

dependencies {
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.foundation)
    implementation(libs.compose.material3)
    implementation(libs.compose.ui.tooling.preview)
    implementation(libs.activity.compose)
    implementation(libs.coroutines.android)
    implementation(libs.serialization.json)
    implementation(libs.okhttp)
    debugImplementation(libs.compose.ui.tooling)
    debugImplementation(libs.compose.ui.test.manifest)

    testImplementation(libs.junit)
    testImplementation(libs.coroutines.test)
    testImplementation(libs.okhttp.mockwebserver)
    testImplementation(libs.robolectric)
    testImplementation(platform(libs.compose.bom))
    testImplementation(libs.compose.ui.test.junit4)
    testImplementation(libs.espresso.core)
}

// Run inside the existing Android CI job. Local Android-only worktrees can lack the web lane.
val repository = rootProject.projectDir.parentFile
val checkWordsParity = tasks.register<Exec>("checkWordsParity") {
    workingDir(repository)
    commandLine("python3", "-B", "-I", "scripts/check_words_parity_android.py")
}
val checkWebTiming = tasks.register<Exec>("checkWebTiming") {
    workingDir(repository)
    commandLine("python3", "-B", "-I", "android/gen_web_timing.py", "--check")
}
val integrated = repository.resolve("web/src/c").isDirectory || System.getenv("CI") == "true"
val snapshots = !System.getenv("UNCHEESE_SNAPSHOT_DIR").isNullOrBlank()
tasks.withType<org.gradle.api.tasks.testing.Test>().configureEach {
    if (integrated) dependsOn(checkWordsParity, checkWebTiming)
    if (snapshots) {
        outputs.upToDateWhen { false }
        outputs.doNotCacheIf("Export design snapshots") { true }
    }
}

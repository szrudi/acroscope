plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
}

android {
    namespace = "org.acroscope.companion"
    compileSdk {
        version = release(37) { minorApiLevel = 1 }      // Compose 1.13 asks for 37.1
    }

    defaultConfig {
        applicationId = "org.acroscope.companion"
        minSdk = 33
        targetSdk = 36
        versionCode = 27
        versionName = "0.3.25"
    }
    signingConfigs {
        // the debug key, in the repo on purpose: a debug build from any machine or from CI then updates the one on
        // the phone instead of asking for an uninstall, which would take the pending batches with it. Not a secret.
        getByName("debug") {
            storeFile = rootProject.file("debug.keystore")
            storePassword = "android"
            keyAlias = "androiddebugkey"
            keyPassword = "android"
        }
    }
    buildTypes {
        debug {
            applicationIdSuffix = ".debug"               // beside a release build, never over it: their keys differ
            versionNameSuffix = "-debug"
        }
        // Never signed here, with any key: the build makes app-release-unsigned.apk, which no phone installs, and
        // scripts/sign-apk.sh signs that afterwards with the key the environment hands it. So Gradle, its plugins
        // and the libraries never run beside the key, and a build without one cannot come out signed with another.
        release {
            signingConfig = null
            isDebuggable = false
            // Not minified: the tests run the classes as they are compiled, so no test here reaches what R8 would
            // make of them, and the app's own lines name an exception by its class. The APK is larger for it.
            isMinifyEnabled = false
        }
    }
    buildFeatures {
        compose = true
        buildConfig = true                               // BuildConfig.VERSION_NAME: the screen names the version
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    testOptions {
        unitTests {
            isIncludeAndroidResources = true
        }
    }
}

// The release build stays unsigned, whoever edits the build types: a signing config there (the debug one, to have
// something that installs) would put a key anyone has under the release app's id.
afterEvaluate {
    check(android.buildTypes.getByName("release").signingConfig == null) {
        "the release build is not signed by Gradle: take the signing config off its build type. scripts/sign-apk.sh signs app-release-unsigned.apk with the key the environment hands it."
    }
}
tasks.matching { it.name == "assembleRelease" }.configureEach {
    doLast {
        println("The release APK is unsigned (app/build/outputs/apk/release/app-release-unsigned.apk): no phone installs it as it is. scripts/sign-apk.sh signs it, with the key the environment hands it.")
    }
}

// The Android runtime the unit tests run in (Robolectric), fetched by Gradle like any dependency: Robolectric's own
// download of these 220 MB at test time hung for 28 minutes and failed here, and a cached, pinned jar is the better
// arrangement anyway.
val robolectricRuntime = configurations.create("robolectricRuntime") { isTransitive = false }
val robolectricJars = tasks.register<Copy>("robolectricJars") {
    from(robolectricRuntime)
    into(layout.buildDirectory.dir("robolectric"))
}
tasks.withType<Test>().configureEach {
    dependsOn(robolectricJars)
    maxHeapSize = "1g"
    maxParallelForks = 1
    systemProperty("robolectric.offline", "true")
    systemProperty("robolectric.dependency.dir", layout.buildDirectory.dir("robolectric").get().asFile.path)
    testLogging {
        events("failed")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}

dependencies {
    robolectricRuntime(libs.robolectric.android)
    implementation(project(":core"))
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.material3)
    implementation(libs.activity.compose)
    implementation(libs.core.ktx)
    implementation(libs.lifecycle.runtime.compose)
    implementation(libs.work.runtime)
    implementation(libs.coroutines.android)

    testImplementation(testFixtures(project(":core")))
    testImplementation(libs.junit)
    testImplementation(libs.kotlin.test)
    testImplementation(libs.robolectric)
    testImplementation(libs.androidx.test.core)
    testImplementation(libs.work.testing)
    testImplementation(libs.coroutines.test)
    testImplementation(platform(libs.compose.bom))
    testImplementation(libs.compose.ui.test.junit4)
    debugImplementation(platform(libs.compose.bom))
    debugImplementation(libs.compose.ui.test.manifest)
}

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.qbquiz.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.qbquiz.app"
        minSdk = 24
        targetSdk = 34
        versionCode = 72
        versionName = "4.15.5"
        val webClientId = System.getenv("QB_GOOGLE_WEB_CLIENT_ID").orEmpty().replace("\"", "")
        buildConfigField("String", "GOOGLE_WEB_CLIENT_ID", "\"$webClientId\"")
    }

    buildFeatures {
        buildConfig = true
    }

    signingConfigs {
        create("fixed") {
            storeFile = file("qb-update.jks")
            storePassword = System.getenv("QB_STORE_PASSWORD").takeIf { !it.isNullOrBlank() } ?: "qbquiz123"
            keyAlias = System.getenv("QB_KEY_ALIAS").takeIf { !it.isNullOrBlank() } ?: "qbquiz"
            keyPassword = System.getenv("QB_KEY_PASSWORD").takeIf { !it.isNullOrBlank() } ?: "qbquiz123"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("fixed")
        }
        debug {
            signingConfig = signingConfigs.getByName("fixed")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.activity:activity-ktx:1.9.2")
    implementation("com.google.android.gms:play-services-auth:21.2.0")
}

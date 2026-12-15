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
        versionCode = 37
        versionName = "4.7.5"
    }

    signingConfigs {
        create("fixed") {
            storeFile = file("qb-update.jks")
            storePassword = "qbquiz123"
            keyAlias = "qbquiz"
            keyPassword = "qbquiz123"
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
}

plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

val buildNumber = (System.getenv("GITHUB_RUN_NUMBER") ?: "1").toInt()

android {
    namespace = "ua.batpy"
    compileSdk = 35

    defaultConfig {
        applicationId = "ua.batpy"
        minSdk = 24
        targetSdk = 34
        versionCode = buildNumber
        versionName = "1.$buildNumber"
        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a")
        }
    }

    // Один і той самий ключ для всіх збірок, щоб нова версія ставилася поверх старої
    signingConfigs {
        getByName("debug") {
            storeFile = file("batpy.keystore")
            storePassword = "batpy123"
            keyAlias = "batpy"
            keyPassword = "batpy123"
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

chaquopy {
    defaultConfig {
        // Для Python 3.10 є готова бібліотека Pillow під Android
        version = "3.10"
        pip {
            install("-r", "requirements.txt")
        }
    }
}

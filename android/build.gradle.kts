import java.util.Properties

plugins {
    id("com.android.application") version "9.5.3" apply false  // (builds the Kotlin itself)
}

// local.properties (not in git) may say where the build output goes: catfin.build=<folder>
val local = Properties().apply { rootProject.file("local.properties").takeIf { it.exists() }?.inputStream()?.use { load(it) } }
local.getProperty("catfin.build")?.let { folder ->
    allprojects { layout.buildDirectory.set(file("$folder/${project.name}")) }
}

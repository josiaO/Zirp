# R8 rules for the release app. The libraries (OkHttp, CameraX, kotlinx.serialization) bring their own.

# The source is public: hidden names would protect nothing, and an error report from a site
# would be unreadable.
-dontobfuscate
-keepattributes SourceFile,LineNumberTable

# What the kiosk says to the Site Service. kotlinx.serialization finds a class's serializer through
# its companion; keep both for every message, so a money operation never fails in a release only.
-keepattributes RuntimeVisibleAnnotations,AnnotationDefault,InnerClasses
-keepclassmembers @kotlinx.serialization.Serializable class com.zirp.kiosk.** {
    <fields>;
    *** Companion;
}
-keepclasseswithmembers class com.zirp.kiosk.** {
    kotlinx.serialization.KSerializer serializer(...);
}
-keep class com.zirp.kiosk.**$$serializer { *; }

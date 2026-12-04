package com.cardscout.glasses.hardware

/** Glasses-side permissions (granted through the Meta AI app for the real device). */
enum class GlassesPermission { CAMERA, MICROPHONE }

enum class PermissionState { GRANTED, DENIED, UNKNOWN }

interface PermissionsManager : HardwareComponent {
  override val capability: Capability get() = Capability.PERMISSIONS

  suspend fun check(permission: GlassesPermission): HwResult<PermissionState>

  /** May leave the app (Meta AI app permission sheet) and suspend until the user answers. */
  suspend fun request(permission: GlassesPermission): HwResult<PermissionState>
}

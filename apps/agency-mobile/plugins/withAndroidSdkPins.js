/**
 * Release pass (2026-11-23) — Google Play requires new apps and updates to target Android 16 (API 36) since
 * 2026-08-31. Expo SDK 57 / RN 0.86 default to 36 through the version catalog, but the autolinking root plugin falls
 * back to 35 when the catalog has no value; pin the three levels explicitly in gradle.properties so a toolchain
 * change can never silently produce a store build Play rejects. Verified again in the built AAB (BUILD_INFO.json).
 */
const { withGradleProperties } = require('expo/config-plugins');

const PINS = { 'android.compileSdkVersion': '36', 'android.targetSdkVersion': '36', 'android.minSdkVersion': '24' };

module.exports = function withAndroidSdkPins(config) {
  return withGradleProperties(config, (cfg) => {
    for (const [key, value] of Object.entries(PINS)) {
      const hit = cfg.modResults.find((p) => p.type === 'property' && p.key === key);
      if (hit) hit.value = value; else cfg.modResults.push({ type: 'property', key, value });
    }
    return cfg;
  });
};

Crucible — Logo export
======================

Final mark: a dataset "contact sheet" that curates down to a C.

Files
-----
crucible-mark.svg          Emerald C mark on transparent (64x64, scalable)
crucible-icon.svg          App icon — emerald rounded square, dark C (scalable)
icons/crucible-icon-*.png  App icon raster: 256/32/16 (the sizes the app ships;
                           see frontend/public/). The original export also had
                           1024/512/128/64/48 and a crucible-mark raster set —
                           dropped as unused; regenerate from the SVGs if needed.
icons/crucible.ico         Windows multi-size app icon (16/32/48 BMP + 256 PNG)
                           used by scripts/launcher.ps1 for the taskbar & window.
Crucible Logo Animated.html Standalone looping animation (drop into a splash/loader)

Palette
-------
Emerald  #10B981   Accent  #34D399   Ink  #03130D   Background  #07090B
Type: Geist

The animation resolves the grid into the C, alternating shrink-to-dot and
vanish passes. The static logo is the resolved (vanished) C.

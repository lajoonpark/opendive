# dmgbuild settings for OpenDive's disk image (make_dmg.sh passes app=, background= and icon=).
# A 660 x 400 window with background.png (+ background@2x.png for Retina, found by dmgbuild), the app on the
# left and an Applications shortcut on the right; the positions match the arrow drawn in background.html.
app = defines["app"]                     # noqa: F821  (dmgbuild provides `defines`)
background = defines["background"]       # noqa: F821
icon = defines.get("icon") or None       # noqa: F821  the volume icon in Finder's sidebar and on the desktop

files = [app]
symlinks = {"Applications": "/Applications"}
hide_extensions = ["OpenDive.app"]

format = "ULFO"                          # lzfse: smaller than zlib, opens on macOS 10.11+
filesystem = "HFS+"

window_rect = ((200, 140), (660, 400))
default_view = "icon-view"
show_status_bar = show_tab_view = show_toolbar = show_pathbar = show_sidebar = False
icon_size = 128
text_size = 13
icon_locations = {"OpenDive.app": (165, 190), "Applications": (495, 190)}

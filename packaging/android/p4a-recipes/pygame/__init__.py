"""pygame 2.6.1 for python-for-android.

p4a v2024.01.21 still pins pygame 2.1.0, whose pre-generated C includes
longintrepr.h (removed from CPython's public headers). Building 2.6.1 from
the GitHub source archive lets Cython emit C against the headers we actually
have. Also skips the optional _sprite module and adds the SIMD blitter
sources the Android Setup template omitted (otherwise surface.so is missing
symbols at runtime).
"""
from os.path import exists, join
import os

from pythonforandroid.recipe import current_directory
from pythonforandroid.recipes.pygame import Pygame2Recipe
from pythonforandroid.toolchain import shprint
import sh


class Pygame261Recipe(Pygame2Recipe):
    version = "2.6.1"
    url = "https://github.com/pygame/pygame/archive/{version}.tar.gz"
    depends = ["sdl2", "sdl2_image", "sdl2_mixer", "sdl2_ttf", "setuptools", "jpeg", "png", "cython"]

    def prebuild_arch(self, arch):
        build_dir = self.get_build_dir(arch.arch)
        with current_directory(build_dir):
            tmpl = join("buildconfig", "Setup.Android.SDL2.in")
            if exists(tmpl):
                txt = open(tmpl, encoding="utf-8").read()
                # optional Cython sprite module breaks on newer Cython; pygame.sprite does not need it
                txt = txt.replace(
                    "_sprite src_c/_sprite.c $(SDL) $(DEBUG)",
                    "# _sprite src_c/_sprite.c $(SDL) $(DEBUG)",
                )
                # include SIMD blitters so surface.so has the symbols it references
                old = "surface src_c/surface.c src_c/alphablit.c src_c/surface_fill.c $(SDL) $(DEBUG)"
                new = (
                    "surface src_c/surface.c src_c/alphablit.c src_c/surface_fill.c "
                    "src_c/simd_blitters_sse2.c src_c/simd_blitters_avx2.c $(SDL) $(DEBUG)"
                )
                if old in txt and "simd_blitters_sse2.c" not in txt:
                    txt = txt.replace(old, new)
                open(tmpl, "w", encoding="utf-8").write(txt)
            # 2.6.1's GitHub tarball does not ship pre-generated _sdl2 C except
            # the handwritten touch.c (there is no touch.pyx). Leave that file
            # alone; setup.py will Cythonise the other _sdl2 modules because
            # audio.c is missing. Drop any leftover generated C and the
            # optional _sprite module if a different archive includes them.
            for rel in (
                "src_c/_sdl2/sdl2.c",
                "src_c/_sdl2/audio.c",
                "src_c/_sdl2/video.c",
                "src_c/_sdl2/mixer.c",
                "src_c/_sdl2/controller.c",
                "src_c/_sprite.c",
                "src_c/_sprite.pyx",
            ):
                if exists(rel):
                    os.remove(rel)
        super().prebuild_arch(arch)


recipe = Pygame261Recipe()

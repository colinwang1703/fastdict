"""Build the optional CPython accelerator with a C++17 compiler."""
import os
import shutil
import sys
import sysconfig
from setuptools import Extension, setup

# Relocatable Linux Python builds can name a compiler not on this machine.
if sys.platform.startswith("linux") and "CXX" not in os.environ:
    compiler = (sysconfig.get_config_var("CXX") or "c++").split()[0]
    if not shutil.which(compiler) and shutil.which("c++"):
        os.environ["CXX"] = "c++"

flags = ["/std:c++17", "/O2", "/EHsc"] if sys.platform == "win32" else ["-std=c++17", "-O3"]
setup(ext_modules=[Extension(
    "_fastdict_native", sources=["_fastdict_native.cpp"],
    language="c++", extra_compile_args=flags,
)])

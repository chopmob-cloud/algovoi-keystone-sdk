from setuptools import setup, Extension
from Cython.Build import cythonize

# Ship ONLY the verifier + passport client as compiled submodules of the
# algovoi_keystone namespace. The package __init__ and CLI are owned by the
# algovoi-keystone (meta) distribution, which this package depends on -- so
# algovoi_keystone/__init__.py is never shipped by two dists (the file collision
# that made the installed verifier depend on install order).
#
# Extensions are named with their explicit dotted path so the .so lands at
# algovoi_keystone/<name>.so even though this package ships no __init__.py
# (that directory is a package at runtime via the meta distribution).
extensions = [
    Extension("algovoi_keystone.verify", ["algovoi_keystone/verify.pyx"]),
    Extension("algovoi_keystone.passport", ["algovoi_keystone/passport.pyx"]),
]

setup(ext_modules=cythonize(
    extensions,
    build_dir="build",
    compiler_directives={"language_level": "3", "annotation_typing": False},
))

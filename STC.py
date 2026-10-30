import sys
import os

# Redirect to SRC/STC.py without circular import
_src_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "SRC")
_root_dir = os.path.dirname(os.path.abspath(__file__))
_orig_path = list(sys.path)

try:
    sys.path = [_src_dir] + [p for p in sys.path if os.path.abspath(p) != _root_dir]
    if "STC" in sys.modules and getattr(sys.modules["STC"], "__file__", None) == os.path.abspath(__file__):
        del sys.modules["STC"]
    import STC as _stc_module
    main = _stc_module.main
finally:
    sys.path = _orig_path

if __name__ == "__main__":
    main()

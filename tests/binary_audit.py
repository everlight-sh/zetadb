"""Inspect the produced executable without importing compiler test helpers."""
import platform
import subprocess


def check_imports(symbols):
    # Neo 0.2.22 uses libSystem's dladdr for macOS stack traces.
    allowed = {'_dladdr'} if platform.system() == 'Darwin' else set()
    assert not set(symbols) - allowed, symbols


def audit(binary):
    symbols = subprocess.check_output(['nm', '-u', str(binary)], text=True).strip()
    check_imports(symbols.splitlines())
    if platform.system() == 'Linux':
        headers = subprocess.check_output(['readelf', '-l', str(binary)], text=True)
        dynamic = subprocess.check_output(['readelf', '-d', str(binary)], text=True)
        assert 'INTERP' not in headers and 'NEEDED' not in dynamic
    print('Dependency audit: ' + (symbols or 'no undefined imports') + (
        '; static ELF, no interpreter/shared libraries' if platform.system() == 'Linux'
        else '; macOS loader still requires libSystem'), flush=True)

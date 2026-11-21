"""Inspect the produced executable without importing compiler test helpers."""
import platform
import subprocess


def audit(binary):
    symbols = subprocess.check_output(['nm', '-u', str(binary)], text=True).strip()
    assert not symbols, symbols
    if platform.system() == 'Linux':
        headers = subprocess.check_output(['readelf', '-l', str(binary)], text=True)
        dynamic = subprocess.check_output(['readelf', '-d', str(binary)], text=True)
        assert 'INTERP' not in headers and 'NEEDED' not in dynamic
    print('Dependency audit: no undefined imports' + (
        '; static ELF, no interpreter/shared libraries' if platform.system() == 'Linux'
        else '; macOS loader still requires libSystem'), flush=True)

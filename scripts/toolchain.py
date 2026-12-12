"""Resolve the external Neo compiler with the same rules as ./neo."""
import os
from pathlib import Path
import re
import subprocess

# Earlier native compilers cannot prove zetaDB's bounds checks.
MINIMUM_NATIVE = (0, 2, 4)


def neo_root(directory):
    """The directory holding DIRECTORY's neo launcher, following install.sh's
    bin/neo link, or None when there is no launcher."""
    if (directory/'neo').is_file() and os.access(directory/'neo', os.X_OK):
        return directory.resolve()
    launcher = directory/'bin/neo'
    if launcher.is_file() and os.access(launcher, os.X_OK):
        return launcher.resolve().parent
    return None


def neo_problem(root):
    """Why ROOT (from neo_root) cannot be used, or None when it can."""
    if (root/'neoc/__main__.py').is_file():
        return None
    if not any(os.access(root/path, os.X_OK) for path in ('bin/neoc', '.neo-build/bin/neoc')):
        return f'{root} has no Neo compiler: no bin/neoc, .neo-build/bin/neoc or neoc/'
    try:
        output = subprocess.run([str(root/'neo'), '--version'], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        output = ''
    found = re.findall(r'^Neo (\d+)\.(\d+)\.(\d+)', output, re.M)
    if len(found) != 1:
        return f'{root}: could not read the version from neo --version'
    version = tuple(int(part) for part in found[0])
    if version < MINIMUM_NATIVE:
        return f'{root} has Neo {".".join(map(str, version))}; zetaDB needs Neo 0.2.4 or later'
    return None


def compiler_home(root):
    configured = os.environ.get('NEO_HOME') or os.environ.get('AXON_HOME')
    if configured:
        home = neo_root(Path(configured))
        if home is None:
            raise ValueError(f'NEO_HOME={configured} has no neo launcher (neo or bin/neo).')
        problem = neo_problem(home)
        if problem:
            raise ValueError(f'NEO_HOME: {problem}.')
        return home
    reasons = []
    preferred = (root/'.neo-version').read_text().strip()
    for candidate in (Path.home()/'.neo/versions'/preferred, root.parent/'neo',
                      root.parent/'axon', Path.home()/'.neo'):
        home = neo_root(candidate)
        if home is None:
            continue
        problem = neo_problem(home)
        if problem is None:
            return home
        reasons.append(problem)
    raise ValueError('Neo compiler not found. Install Neo 0.2.4 or later in ../neo or ~/.neo, or set NEO_HOME.'
                     + ''.join('\n  ' + reason for reason in reasons))

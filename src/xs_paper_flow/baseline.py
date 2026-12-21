"""Resolve the upstream mainline once per experiment, never reset a checkout."""

from pathlib import Path
import subprocess

from .common import load, save


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


def resolve(repo, remote=None, ref=None):
    """Fetch the advertised upstream default branch (or explicit override)."""
    remotes = git(repo, 'remote').splitlines()
    if remote is None:
        remote = 'origin' if 'origin' in remotes else (remotes[0] if len(remotes) == 1 else None)
    if remote not in remotes:
        raise ValueError('Select the upstream remote explicitly; no unambiguous remote configured')
    if ref is None:
        advertised = git(repo, 'ls-remote', '--symref', remote, 'HEAD').splitlines()
        refs = [line.split()[1] for line in advertised if line.startswith('ref: ') and line.endswith('\tHEAD')]
        if len(refs) != 1 or not refs[0].startswith('refs/heads/'):
            raise ValueError('Upstream default branch unknown; explicitly select its mainline ref')
        ref = refs[0]
    if not ref.startswith('refs/heads/'):
        ref = 'refs/heads/' + ref
    git(repo, 'check-ref-format', ref)
    # Fetch exactly the selected ref. FETCH_HEAD supplies the actual fetched
    # revision even if the remote advances between discovery and fetch.
    git(repo, 'fetch', '--no-tags', remote, ref)
    revision = git(repo, 'rev-parse', 'FETCH_HEAD^{commit}')
    return dict(policy='latest_mainline', remote=remote, ref=ref, revision=revision)


def prepare(repo, output, remote=None, ref=None):
    output = Path(output)
    if output.exists():
        receipt = load(output)
        if (remote is not None and receipt['remote'] != remote or
                ref is not None and receipt['ref'] != (ref if ref.startswith('refs/heads/') else 'refs/heads/' + ref)):
            raise ValueError('Baseline already frozen; start a new experiment to change it')
        git(repo, 'cat-file', '-e', receipt['revision'] + '^{commit}')
        return receipt
    receipt = resolve(repo, remote, ref)
    save(output, receipt)
    return receipt

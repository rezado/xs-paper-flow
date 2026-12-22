"""Explicit comparison policy shared by stages, audit and offline reports."""

MODES = ('same_binary', 'cross_binary')
SHARED_IDENTITY = ('source_base_git_sha', 'ref_sha256', 'config_script_sha256',
                   'profile_sha256', 'restorer_sha256')


def mode(config):
    value = config.get('comparison_mode', 'same_binary')
    if value not in MODES:
        raise ValueError('comparison_mode must be same_binary or cross_binary')
    return value


def compatible(before, after, comparison_mode='same_binary'):
    mode({'comparison_mode': comparison_mode})
    if comparison_mode == 'same_binary':
        return before == after
    return all(before[key] == after[key] for key in SHARED_IDENTITY)

"""Plugin namespace; host exports are resolved lazily to avoid import cycles."""
__all__ = ('REGISTRY', 'LOAD_ERRORS', 'PLUGIN_DIRECTORIES', 'PLUGIN_ROOT', 'register', 'discover',
           'plugin_for_profile', 'plugin_for_backend', 'feature_spec', 'plugin_handles',
           'layout_provider', 'asset_path', 'profile_for_selection', 'history_profile',
           'plugin_for_job', 'plugin_errors')


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    from .. import plugin_registry
    return getattr(plugin_registry, name)

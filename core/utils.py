from django.utils.http import url_has_allowed_host_and_scheme


def safe_next(request, default):
    """The ?next= / POST next URL if it points back into this site, else ``default``."""
    target = request.POST.get("next") or request.GET.get("next")
    if target and url_has_allowed_host_and_scheme(target, {request.get_host()}, request.is_secure()):
        return target
    return default


def int_param(value):
    """A request value as an integer (an object id), or None if it isn't one."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

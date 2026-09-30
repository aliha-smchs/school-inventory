from django.conf import settings

from accounts.models import Role


def site(request):
    user = getattr(request, "user", None)
    context = {"SCHOOL_NAME": settings.SCHOOL_NAME, "SITE_URL": settings.SITE_URL}
    if user is not None and user.is_authenticated:
        context["nav"] = {
            "staff": user.has_role_anywhere(Role.STAFF),
            "head": user.has_role_anywhere(Role.HEAD),
            "admin": user.is_superuser,
        }
    return context

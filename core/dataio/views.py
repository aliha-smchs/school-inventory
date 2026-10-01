import time
import uuid
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils.text import slugify
from django.views.decorators.http import require_GET

from accounts.models import Department, Role
from circulation.models import PersonKind
from inventory.models import Category, Location
from inventory.views import filtered_items

from .examples import item_example
from .exporters import item_table
from .importers import IMPORTERS, RowError
from .tabular import XLSX_TYPE, TableError, read_table, table_response

SAMPLES_DIR = settings.BASE_DIR / "samples"
ALLOWED_SUFFIXES = {".csv", ".xlsx"}
MAX_PREVIEW_ROWS = 500
MAX_IMPORT_BYTES = 10 * 1024 * 1024
IMPORT_FILE_LIFETIME = 24 * 60 * 60  # seconds


@require_GET
def export_items(request):
    items = filtered_items(request).qs.order_by("tag")
    headers, rows = item_table(items)
    return table_response(headers, rows, "items", request.GET.get("format", "csv"))


@require_GET
def sample_file(request, key):
    if key == "items":
        return _item_example(request)
    path = SAMPLES_DIR / f"{key}.csv"
    if key not in IMPORTERS or not path.exists():
        raise Http404
    return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name)


def _example_categories(user):
    """The categories the user can import items into."""
    return (
        Category.objects.for_user(user, Role.HEAD)
        .active()
        .filter(Q(department__isnull=True) | Q(department__is_active=True))
        .select_related("department")
    )


def _item_example(request):
    """An Excel file with a column for each custom field of the user's categories (or of one)."""
    _importer(request, "items")
    categories = _example_categories(request.user)
    departments = Department.objects.for_user(request.user, Role.HEAD).active()
    filename = "items-example"
    pk = request.GET.get("category", "")
    if pk:
        category = categories.filter(pk=pk).first() if pk.isdigit() else None
        if category is None:
            raise Http404
        categories = [category]
        if category.department_id:
            departments = [category.department]
        filename += f"-{slugify(category.name)}"
    content = item_example(categories, departments, Location.objects.filter(is_active=True))
    response = HttpResponse(content, content_type=XLSX_TYPE)
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response


def _importer(request, key):
    importer_cls = IMPORTERS.get(key)
    if importer_cls is None:
        raise Http404
    if not importer_cls.allowed(request.user):
        raise PermissionDenied
    return importer_cls


def _options(key, data, user):
    if key != "people":
        return {}
    return {
        "default_kind": data.get("default_kind") or PersonKind.STUDENT,
        # Deactivating affects borrowers school-wide, beyond any one department.
        "deactivate_missing": user.is_superuser and data.get("deactivate_missing") == "on",
    }


def import_upload(request, key):
    importer_cls = _importer(request, key)
    if request.method == "POST":
        upload = request.FILES.get("file")
        suffix = Path(upload.name).suffix.lower() if upload else ""
        if not upload or suffix not in ALLOWED_SUFFIXES:
            messages.error(request, "Choose a .csv or .xlsx file.")
        elif upload.size > MAX_IMPORT_BYTES:
            messages.error(request, f"The file is too large (limit {MAX_IMPORT_BYTES // 1024 // 1024} MB).")
        else:
            settings.IMPORT_DIR.mkdir(parents=True, exist_ok=True)
            _purge_stale_imports()
            token = uuid.uuid4().hex
            path = settings.IMPORT_DIR / f"{token}{suffix}"
            with open(path, "wb") as handle:
                for chunk in upload.chunks():
                    handle.write(chunk)
            request.session[f"import-{token}"] = {
                "key": key,
                "path": str(path),
                "name": upload.name,
                "options": _options(key, request.POST, request.user),
            }
            return redirect("dataio:preview", key=key, token=token)
    return render(
        request,
        "core/import_upload.html",
        {
            "importer": importer_cls,
            "key": key,
            "person_kinds": PersonKind.choices,
            "example_categories": _example_categories(request.user) if key == "items" else None,
        },
    )


def _purge_stale_imports():
    """Delete uploads that were never confirmed; they can hold students' personal data."""
    cutoff = time.time() - IMPORT_FILE_LIFETIME
    for path in settings.IMPORT_DIR.iterdir():
        if path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)


def import_preview(request, key, token):
    importer_cls = _importer(request, key)
    info = request.session.get(f"import-{token}")
    if not info or info["key"] != key or not Path(info["path"]).exists():
        messages.error(request, "That upload has expired. Please upload the file again.")
        return redirect("dataio:upload", key=key)
    importer = importer_cls(request.user, info["options"])
    try:
        headers, rows = read_table(info["path"])
        results = importer.plan(headers, rows)
    except (TableError, RowError) as error:
        messages.error(request, str(error))
        return redirect("dataio:upload", key=key)

    if request.method == "POST":
        try:
            summary = importer.apply(results)
        except RowError as error:
            messages.error(request, str(error))
        else:
            Path(info["path"]).unlink(missing_ok=True)
            request.session.pop(f"import-{token}", None)
            labels = {"create": "created", "update": "updated", "deactivated": "deactivated"}
            parts = [f"{n} {labels[action]}" for action, n in summary.items() if n and action in labels]
            messages.success(request, "Import finished: " + (", ".join(parts) or "nothing to change") + ".")
            return redirect(_after_import(key))

    counts = {}
    for result in results:
        counts[result.action] = counts.get(result.action, 0) + 1
    shown = [r for r in results if r.action != "unchanged"][:MAX_PREVIEW_ROWS]
    return render(
        request,
        "core/import_preview.html",
        {
            "importer": importer_cls,
            "key": key,
            "info": info,
            "results": shown,
            "counts": counts,
            "notices": importer.notices,
            "has_errors": counts.get("error", 0) > 0,
            "to_apply": counts.get("create", 0) + counts.get("update", 0),
            "total": len(results),
        },
    )


def _after_import(key):
    return {"items": "inventory:item_list", "people": "circulation:person_list"}.get(
        key, "circulation:checkout_list"
    )

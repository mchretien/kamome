"""Setup wizard (e-reader, e-mail or Dropbox, sources, summary) and the
settings hub.

The wizard stays reachable from Settings: every step is also an edit page.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData

from kamome.adapters.dropbox import KOBO_FOLDER, DropboxError, authorize_url, pkce_pair
from kamome.adapters.epub_sample import build_test_epub
from kamome.adapters.smtp import SmtpConfig, SmtpError
from kamome.adapters.suwayomi.interface import SuwayomiError
from kamome.domain import kindle, readers, smtp_rules
from kamome.logging_setup import get_logger
from kamome.services.kindle_mail import kindle_message
from kamome.services.ratelimit import Rule
from kamome.services.settings import SMTP_SECURITY, Resolved, SettingsError
from kamome.services.sources import ExtensionFilter, SourcesError, filter_extensions
from kamome.web.deps import AppContainer, ContainerDep, SessionDep
from kamome.web.i18n import translate
from kamome.web.security import OwnerDep, enforce_rate_limit
from kamome.web.templating import render, request_lang

router = APIRouter()
log = get_logger(__name__)

STEPS = ("kindle", "smtp", "sources", "summary")  # the "kindle" step picks the e-reader
KOBO_STEPS = ("kindle", "dropbox", "sources", "summary")
APP_KEY = re.compile(r"^[a-z0-9]{8,64}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TEST_RULE = Rule(limit=10, window_seconds=10 * 60)


def _form_str(form: FormData, name: str) -> str:
    value = form.get(name)
    return value.strip() if isinstance(value, str) else ""


def _editable(values: dict[str, Resolved], updates: dict[str, Any]) -> dict[str, Any]:
    """Drop keys managed by the environment: their inputs are disabled anyway."""
    return {k: v for k, v in updates.items() if not values[k].managed_by_env}


async def _step_context(container: AppContainer, db: SessionDep, step: str) -> dict[str, Any]:
    values = await container.prefs.all(db)
    steps: tuple[str, ...] = KOBO_STEPS if values["reader.kind"].value == readers.KOBO else STEPS
    if step not in steps:  # e-mail stays reachable from Settings with a Kobo
        steps = (*steps[:1], step, *steps[1:])
    return {"step": step, "steps": steps, "values": values}


def _reader_choices() -> dict[str, Any]:
    return {"profiles": kindle.KINDLE_PROFILES, "kobo_profiles": readers.KOBO_PROFILES}


# --------------------------------------------------------------- navigation
@router.get("/onboarding")
async def onboarding_start(_auth: OwnerDep) -> RedirectResponse:
    return RedirectResponse("/onboarding/kindle", status_code=303)


@router.get("/settings", response_class=HTMLResponse)
async def settings_hub(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    return render(request, "settings.html", {"values": await container.prefs.all(db)})


# ------------------------------------------------------------------- kindle
@router.get("/onboarding/kindle", response_class=HTMLResponse)
async def kindle_page(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    ctx = await _step_context(container, db, "kindle")
    return render(request, "onboarding/kindle.html", {**ctx, **_reader_choices()})


@router.post("/onboarding/kindle", response_class=HTMLResponse, response_model=None)
async def kindle_save(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> Response:
    form = await request.form()
    values = await container.prefs.all(db)
    reader = _form_str(form, "reader_kind") or values["reader.kind"].value
    email, profile = _form_str(form, "kindle_email"), _form_str(form, "kindle_profile")
    kobo_profile = _form_str(form, "kobo_profile")
    errors: dict[str, str] = {}
    updates: dict[str, Any] = {"reader.kind": reader}
    if reader == readers.KOBO:
        updates["kobo.profile"] = kobo_profile
    else:
        updates |= {"kindle.email": email, "kindle.profile": profile}
    updates = _editable(values, updates)
    if reader not in readers.READERS:
        errors["reader_kind"] = "kindle.invalid_reader"
    if "kindle.email" in updates and not kindle.is_kindle_address(email):
        errors["kindle_email"] = "kindle.invalid_address"
    if "kindle.profile" in updates and profile not in kindle.PROFILE_CODES:
        errors["kindle_profile"] = "kindle.invalid_profile"
    if "kobo.profile" in updates and kobo_profile not in readers.KOBO_PROFILE_CODES:
        errors["kobo_profile"] = "kindle.invalid_profile"
    if errors:
        ctx = await _step_context(container, db, "kindle")
        return render(
            request,
            "onboarding/kindle.html",
            {**ctx, **_reader_choices(), "errors": errors, "form": dict(form)},
            status_code=400,
        )
    await container.prefs.set_many(db, updates)
    log.info("settings.reader_saved", reader=reader, profile=updates.get("kobo.profile", profile))
    next_step = "dropbox" if reader == readers.KOBO else "smtp"
    return RedirectResponse(f"/onboarding/{next_step}", status_code=303)


# ------------------------------------------------------------------ dropbox
async def _render_dropbox(
    request: Request,
    container: AppContainer,
    db: SessionDep,
    *,
    error: str | None = None,
    notice: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    ctx = await _step_context(container, db, "dropbox")
    values = ctx["values"]
    return render(
        request,
        "onboarding/dropbox.html",
        {
            **ctx,
            "connected": values["dropbox.refresh_token"].is_set
            and values["dropbox.app_key"].is_set,
            "error": error,
            "notice": notice,
            "next_step": ctx["steps"][ctx["steps"].index("dropbox") + 1],
        },
        status_code=status_code,
    )


@router.get("/onboarding/dropbox", response_class=HTMLResponse)
async def dropbox_page(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    notice = request.query_params.get("notice")
    allowed = {"dropbox.key_saved", "dropbox.disconnected"}
    return await _render_dropbox(
        request, container, db, notice=notice if notice in allowed else None
    )


@router.post("/onboarding/dropbox/key", response_class=HTMLResponse, response_model=None)
async def dropbox_key(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> Response:
    key = _form_str(await request.form(), "dropbox_app_key").lower()
    if not APP_KEY.fullmatch(key):
        return await _render_dropbox(
            request, container, db, error="dropbox.invalid_key", status_code=400
        )
    if key != await container.prefs.get(db, "dropbox.app_key"):
        await _forget_dropbox(container, db)  # a token belongs to one app
    await container.prefs.set_many(db, {"dropbox.app_key": key})
    return RedirectResponse("/onboarding/dropbox?notice=dropbox.key_saved", status_code=303)


@router.get("/onboarding/dropbox/authorize")
async def dropbox_authorize(
    container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    """Send the owner to Dropbox, which then shows a code to paste back."""
    key = str(await container.prefs.get(db, "dropbox.app_key"))
    if not key:
        return RedirectResponse("/onboarding/dropbox", status_code=303)
    verifier, challenge = pkce_pair()
    await container.prefs.set_many(db, {"dropbox.pkce_verifier": verifier})
    return RedirectResponse(authorize_url(key, challenge), status_code=303)


@router.post("/onboarding/dropbox/code", response_class=HTMLResponse)
async def dropbox_code(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    code = _form_str(await request.form(), "dropbox_code")[:200]
    key = str(await container.prefs.get(db, "dropbox.app_key"))
    verifier = str(await container.prefs.get(db, "dropbox.pkce_verifier"))
    if not code or not key or not verifier:
        return await _render_dropbox(
            request, container, db, error="dropbox.bad_code", status_code=400
        )
    try:
        refresh = await container.dropbox.exchange_code(key, code, verifier)
        token = await container.dropbox.access_token(key, refresh)
        account = await container.dropbox.account_name(token)
        folder = await container.dropbox.folder_exists(token, KOBO_FOLDER)
    except DropboxError as exc:
        log.warning("dropbox.connect_failed", error=exc.code)
        return await _render_dropbox(request, container, db, error=exc.code, status_code=400)
    await container.prefs.set_many(
        db, {"dropbox.refresh_token": refresh, "dropbox.account": account[:200]}
    )
    await container.prefs.clear(db, "dropbox.pkce_verifier")
    log.info("dropbox.connected", kobo_folder=folder)
    notice = "dropbox.connected" if folder else "dropbox.connected_no_folder"
    return await _render_dropbox(request, container, db, notice=notice)


@router.post("/onboarding/dropbox/test", response_class=HTMLResponse)
async def dropbox_test(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    key = str(await container.prefs.get(db, "dropbox.app_key"))
    refresh = str(await container.prefs.get(db, "dropbox.refresh_token"))
    if not key or not refresh:
        return await _render_dropbox(request, container, db)
    try:
        token = await container.dropbox.access_token(key, refresh)
        folder = await container.dropbox.folder_exists(token, KOBO_FOLDER)
    except DropboxError as exc:
        return await _render_dropbox(request, container, db, error=exc.code, status_code=502)
    notice = "dropbox.folder_ok" if folder else "dropbox.connected_no_folder"
    return await _render_dropbox(request, container, db, notice=notice)


@router.post("/onboarding/dropbox/disconnect")
async def dropbox_disconnect(
    container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    key = str(await container.prefs.get(db, "dropbox.app_key"))
    refresh = str(await container.prefs.get(db, "dropbox.refresh_token"))
    if key and refresh:
        try:
            await container.dropbox.revoke(await container.dropbox.access_token(key, refresh))
        except DropboxError as exc:
            log.info("dropbox.revoke_skipped", error=exc.code)
    await _forget_dropbox(container, db)
    log.info("dropbox.disconnected")
    return RedirectResponse("/onboarding/dropbox?notice=dropbox.disconnected", status_code=303)


async def _forget_dropbox(container: AppContainer, db: SessionDep) -> None:
    for key in ("dropbox.refresh_token", "dropbox.pkce_verifier", "dropbox.account"):
        await container.prefs.clear(db, key)


# --------------------------------------------------------------------- smtp
def _parse_smtp(
    form: FormData, values: dict[str, Resolved]
) -> tuple[dict[str, Any], dict[str, str]]:
    password = form.get("smtp_password")
    raw: dict[str, str] = {
        "smtp.host": _form_str(form, "smtp_host"),
        "smtp.port": _form_str(form, "smtp_port"),
        "smtp.security": _form_str(form, "smtp_security"),
        "smtp.username": _form_str(form, "smtp_username"),
        "smtp.password": password if isinstance(password, str) else "",
        "smtp.from_address": _form_str(form, "smtp_from_address"),
        "owner.email": _form_str(form, "owner_email"),
        "mail.max_attachment_mb": _form_str(form, "max_attachment_mb"),
    }
    errors: dict[str, str] = {}
    if not raw["smtp.host"]:
        errors["smtp_host"] = "smtp.host_required"
    if not str(raw["smtp.port"]).isdigit() or not 0 < int(raw["smtp.port"]) < 65536:
        errors["smtp_port"] = "smtp.invalid_port"
    if raw["smtp.security"] not in SMTP_SECURITY:
        errors["smtp_security"] = "smtp.invalid_security"
    raw["smtp.password"] = smtp_rules.clean_password(raw["smtp.host"], raw["smtp.password"])
    errors.update(
        smtp_rules.identity_errors(
            host=raw["smtp.host"],
            username=raw["smtp.username"],
            from_address=raw["smtp.from_address"],
            has_password=bool(raw["smtp.password"]) or values["smtp.password"].is_set,
        )
    )
    if raw["owner.email"] and not EMAIL.fullmatch(raw["owner.email"]):
        errors["owner_email"] = "smtp.invalid_email"
    size = str(raw["mail.max_attachment_mb"])
    if not size.isdigit() or not 1 <= int(size) <= kindle.AMAZON_MAX_MB:
        errors["max_attachment_mb"] = "smtp.invalid_size"
    return raw, errors


async def _render_smtp(
    request: Request,
    container: AppContainer,
    db: SessionDep,
    *,
    errors: dict[str, str] | None = None,
    form: dict[str, Any] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    ctx = await _step_context(container, db, "smtp")
    return render(
        request,
        "onboarding/smtp.html",
        {**ctx, "errors": errors or {}, "form": form, "security_options": SMTP_SECURITY},
        status_code=status_code,
    )


@router.get("/onboarding/smtp", response_class=HTMLResponse)
async def smtp_page(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    return await _render_smtp(request, container, db)


@router.post("/onboarding/smtp", response_class=HTMLResponse, response_model=None)
async def smtp_save(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> Response:
    form = await request.form()
    values = await container.prefs.all(db)
    raw, errors = _parse_smtp(form, values)
    errors = {k: v for k, v in errors.items() if not values[_field_key(k)].managed_by_env}
    if errors:
        return await _render_smtp(
            request, container, db, errors=errors, form=dict(form), status_code=400
        )
    try:
        await container.prefs.set_many(db, _editable(values, raw))
    except SettingsError as exc:
        return await _render_smtp(
            request, container, db, errors={"_": exc.code}, form=dict(form), status_code=400
        )
    log.info("settings.smtp_saved", host=raw["smtp.host"])
    return RedirectResponse("/onboarding/sources", status_code=303)


def _field_key(field: str) -> str:
    return {
        "smtp_host": "smtp.host",
        "smtp_port": "smtp.port",
        "smtp_security": "smtp.security",
        "smtp_from_address": "smtp.from_address",
        "owner_email": "owner.email",
        "max_attachment_mb": "mail.max_attachment_mb",
        "smtp_username": "smtp.username",
        "smtp_password": "smtp.password",
    }[field]


@router.post("/onboarding/smtp/test", response_class=HTMLResponse)
async def smtp_test(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    """Send a small EPUB to the Kindle using the values currently in the form."""
    enforce_rate_limit(request, container, "smtp_test", TEST_RULE)
    form = await request.form()
    values = await container.prefs.all(db)

    def pick(field: str, key: str) -> str:
        if values[key].managed_by_env:
            return str(values[key].value)
        return _form_str(form, field) or str(values[key].value)

    kindle_address = str(values["kindle.email"].value)
    if not kindle_address:
        return _test_result(request, ok=False, code="smtp.kindle_missing")
    port = pick("smtp_port", "smtp.port")
    if not port.isdigit():
        return _test_result(request, ok=False, code="smtp.invalid_port")
    host = pick("smtp_host", "smtp.host")
    typed = form.get("smtp_password")
    password = typed if isinstance(typed, str) and typed else values["smtp.password"].value
    config = SmtpConfig(
        host=host,
        port=int(port),
        security=pick("smtp_security", "smtp.security"),
        username=pick("smtp_username", "smtp.username"),
        password=smtp_rules.clean_password(host, password),
        from_address=pick("smtp_from_address", "smtp.from_address"),
    )
    if not config.host or not config.sender:
        return _test_result(request, ok=False, code="smtp.host_required")
    problems = smtp_rules.identity_errors(
        host=config.host,
        username=config.username,
        from_address=config.from_address,
        has_password=bool(config.password),
    )
    if problems:
        return _test_result(request, ok=False, code=next(iter(problems.values())))
    lang = request_lang(request)
    epub = build_test_epub(
        title=translate(lang, "test_epub.title"), body=translate(lang, "test_epub.body"), lang=lang
    )
    message = kindle_message(
        sender=config.sender,
        to=kindle_address,
        filename="kamome-test.epub",
        data=epub,
        subject="kamome test",
    )
    try:
        await container.mailer_factory(config).send(message)
    except SmtpError as exc:
        log.warning("smtp.test_failed", error=exc.code)
        return _test_result(
            request, ok=False, code=exc.code, sender=config.sender, detail=exc.detail
        )
    log.info("smtp.test_sent")
    return _test_result(request, ok=True, code="smtp.test_sent", sender=config.sender)


def _test_result(
    request: Request, *, ok: bool, code: str, sender: str = "", detail: str = ""
) -> HTMLResponse:
    return render(
        request,
        "partials/test_result.html",
        {"ok": ok, "code": code, "sender": sender, "detail": detail},
    )


# ------------------------------------------------------------------ sources
async def _render_sources(
    request: Request,
    container: AppContainer,
    db: SessionDep,
    *,
    notice: str | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    ctx = await _step_context(container, db, "sources")
    suwayomi_error: str | None = None
    try:
        about = await container.suwayomi.about()
        stores = await container.suwayomi.list_extension_stores()
        flaresolverr = await container.suwayomi.get_flaresolverr()
    except SuwayomiError as exc:
        about, stores, flaresolverr = None, [], None
        suwayomi_error = exc.code
    return render(
        request,
        "onboarding/sources.html",
        {
            **ctx,
            "about": about,
            "stores": stores,
            "flaresolverr": flaresolverr,
            "flaresolverr_healthy": await container.sources.flaresolverr_healthy(),
            "suwayomi_error": suwayomi_error,
            "notice": notice,
            "error": error,
        },
        status_code=status_code,
    )


@router.get("/onboarding/sources", response_class=HTMLResponse)
async def sources_page(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    return await _render_sources(request, container, db)


@router.post("/onboarding/sources/repo", response_class=HTMLResponse)
async def sources_set_repo(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    form = await request.form()
    try:
        extensions = await container.sources.set_repo(db, _form_str(form, "repo_url"))
    except SourcesError as exc:
        return await _render_sources(request, container, db, error=exc.code, status_code=400)
    except SettingsError as exc:
        return await _render_sources(request, container, db, error=exc.code, status_code=400)
    except SuwayomiError as exc:
        return await _render_sources(request, container, db, error=exc.code, status_code=502)
    log.info("sources.repo_saved", extensions=len(extensions))
    return await _render_sources(request, container, db, notice="sources.repo_saved")


@router.post("/onboarding/sources/repo/remove", response_class=HTMLResponse)
async def sources_remove_repo(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    try:
        await container.sources.remove_repo(db)
    except (SuwayomiError, SettingsError) as exc:
        return await _render_sources(request, container, db, error=exc.code, status_code=502)
    return await _render_sources(request, container, db, notice="sources.repo_removed")


@router.post("/onboarding/sources/flaresolverr", response_class=HTMLResponse)
async def sources_flaresolverr(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    form = await request.form()
    enabled = form.get("enabled") == "on"
    try:
        await container.sources.set_flaresolverr(db, enabled)
    except (SuwayomiError, SettingsError) as exc:
        return await _render_sources(request, container, db, error=exc.code, status_code=502)
    notice = "sources.flaresolverr_on" if enabled else "sources.flaresolverr_off"
    return await _render_sources(request, container, db, notice=notice)


@router.get("/onboarding/sources/extensions", response_class=HTMLResponse)
async def sources_extensions(
    request: Request,
    container: ContainerDep,
    _auth: OwnerDep,
    q: str = "",
    lang: str = "",
    installed: str = "",
) -> HTMLResponse:
    try:
        extensions = await container.suwayomi.list_extensions()
    except SuwayomiError as exc:
        return render(request, "partials/extensions.html", {"error": exc.code, "extensions": []})
    langs = sorted({e.lang for e in extensions})
    selected = filter_extensions(
        extensions, ExtensionFilter(query=q[:100], lang=lang[:10], installed_only=installed == "on")
    )
    return render(
        request,
        "partials/extensions.html",
        {
            "extensions": selected[:200],
            "total": len(selected),
            "langs": langs,
            "q": q,
            "lang_filter": lang,
            "installed_only": installed == "on",
        },
    )


@router.post("/onboarding/sources/extensions/{pkg_name}/{action}", response_class=HTMLResponse)
async def sources_extension_action(
    request: Request, pkg_name: str, action: str, container: ContainerDep, _auth: OwnerDep
) -> HTMLResponse:
    if action not in {"install", "uninstall"} or not re.fullmatch(r"[\w.]{1,200}", pkg_name):
        return render(request, "partials/extension_row.html", {"error": "sources.bad_request"})
    try:
        if action == "install":
            extension = await container.sources.install_extension(pkg_name)
        else:
            extension = await container.suwayomi.uninstall_extension(pkg_name)
    except (SuwayomiError, SourcesError) as exc:
        log.warning("sources.extension_action_failed", action=action, pkg=pkg_name, error=exc.code)
        # Keep the row and its button, so the owner can try again.
        known = await container.sources.find_extension(pkg_name)
        return render(request, "partials/extension_row.html", {"error": exc.code, "ext": known})
    log.info("sources.extension_changed", action=action, pkg=pkg_name)
    return render(request, "partials/extension_row.html", {"ext": extension})


# ------------------------------------------------------------------ summary
@router.get("/onboarding/summary", response_class=HTMLResponse)
async def summary_page(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    ctx = await _step_context(container, db, "summary")
    try:
        installed = [e for e in await container.suwayomi.list_extensions() if e.installed]
        suwayomi_ok = True
    except SuwayomiError:
        installed, suwayomi_ok = [], False
    return render(
        request,
        "onboarding/summary.html",
        {**ctx, "installed": installed, "suwayomi_ok": suwayomi_ok},
    )


@router.post("/onboarding/complete")
async def onboarding_complete(
    container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    await container.prefs.set_many(db, {"onboarding.completed": True})
    log.info("onboarding.completed")
    return RedirectResponse("/", status_code=303)

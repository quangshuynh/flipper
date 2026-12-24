"""Server-rendered reseller dashboard over Flipper's existing services."""

from __future__ import annotations

import mimetypes
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from functools import partial
from uuid import uuid4
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from acquisition import acquire_opportunity
from deals.analysis import ASSUMPTION_NAMES, analyze_deal, score_deal
from deals.categories import DealCategory, normalize_category
from deals.comparables import (
    Comparable,
    ComparableCondition,
    ComparableEvidenceSet,
    ComparableType,
)
from deals.ebay import EBAY_CATEGORY_MAP, normalize_ebay_item, normalize_search_results
from deals.listing_state import ListingResearchMode
from deals.outcomes import build_decision_outcome
from deals.models import CostComponent, DealOpportunity, Money as DealMoney, SourceIdentity
from deals.research import EphemeralResearchStore
from deals.snapshots import SnapshotPayloadError
from deals.scoring import present_deal_score, present_frozen_deal_score
from ebay.compliance import app
from ebay.discovery import DiscoveryConfig, EbayDiscoveryClient, EbayDiscoveryError
from ebay.active_listings import ActiveListingsApiError, ActiveListingsClient
from ebay.listing_workflow import import_listing, reconcile_listings, sync_listings
from ebay.fulfillment import FulfillmentApiError, FulfillmentClient
from ebay.reconciliation import reconcile_ebay_orders
from ebay.sale_import import SaleImportStatus, import_ebay_sales
from ebay.seller_oauth import SellerOAuthClient, SellerOAuthConfig, SellerOAuthError
from inventory.store import (
    InventoryNotFoundError,
    InventoryValidationError,
    InventoryStore,
    ResearchSnapshotNotFoundError,
    ResearchSnapshotValidationError,
)
from reports.csv_export import EXPORTS, ExportError
from research.buying_plan import BuyingPlans
from research.evidence import Comparables
from research.links import search_links
from research.prospects import PROSPECT_SOURCES
from research.snapshots import save_snapshot
from web import ebay_account, security as web_security
from web.context import (
    ROOT,
    STATIC,
    initialize_storage,
    open_store as _store,
    post_fields as _post_fields,
    redirect as _redirect,
    render as _render,
    templates,
    today as _today,
)
from web.deal_comparison import (
    Candidate,
    differences,
    from_listing,
    from_plan,
    side_by_side,
)
from web.item_page import explain
from web.passwords import verify_password
from web.possible_purchases import possible_purchases
from web.saved_research import comparisons, saved_research
from web.routes import (
    data,
    fees,
    item_costs,
    item_details,
    items,
    listing_text,
    pricing,
    prospects,
    research,
    results,
    sales,
    selling,
)

load_dotenv(ROOT / ".env")

# The private web app has no API clients, so FastAPI's generated schema and interactive docs are
# dropped rather than exposed. The standalone `ebay.compliance:app` entry point is unaffected.
_FRAMEWORK_DOC_PATHS = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
app.openapi_url = app.docs_url = app.redoc_url = app.swagger_ui_oauth2_redirect_url = None
app.router.routes[:] = [
    route for route in app.router.routes if getattr(route, "path", None) not in _FRAMEWORK_DOC_PATHS
]
# Windows can have another type registered for script files, and browsers refuse to run those.
mimetypes.add_type("text/javascript", ".js")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
# One central, deny-by-default boundary in front of every route; see web/security.py.
app.middleware("http")(web_security.security_middleware)
for pages in (
    results,
    items,
    item_details,
    item_costs,
    research,
    pricing,
    listing_text,
    selling,
    sales,
    prospects,
    fees,
    data,
):
    app.include_router(pages.router)
research_store = EphemeralResearchStore()
# What can keep the owner's own eBay data away: the connection, or the service behind each page.
_NO_LISTINGS = (SellerOAuthError, ActiveListingsApiError)
_NO_ORDERS = (SellerOAuthError, FulfillmentApiError)
RESEARCH_COOKIE = "flipper_research"


_base_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _lifespan(application):
    """Refuse to start unless security, storage configuration, and migrations all succeed."""
    web_security.current_config()
    initialize_storage()
    async with _base_lifespan(application) as state:
        yield state


app.router.lifespan_context = _lifespan


def _live_listing_results(store: InventoryStore):
    oauth = SellerOAuthClient(SellerOAuthConfig.from_environment())
    listings = ActiveListingsClient(oauth).get_active_listings()
    return reconcile_listings(store, listings)


def _live_order_review(store: InventoryStore):
    """Fetch a bounded recent window and pair every line with local reconciliation."""
    end = datetime.now(timezone.utc) - timedelta(minutes=5)
    start = end - timedelta(days=30)
    oauth = SellerOAuthClient(SellerOAuthConfig.from_environment())
    orders = FulfillmentClient(oauth).get_orders(start, end)
    matches = reconcile_ebay_orders(orders, store.list())
    order_by_id = {order.order_id: order for order in orders}
    return [{"order": order_by_id[result.order_id], "match": result} for result in matches]


def _discovery() -> EbayDiscoveryClient:
    return EbayDiscoveryClient(DiscoveryConfig.from_environment())


def _can_search_ebay() -> bool:
    """Whether the keys for searching eBay are set. This does not contact eBay."""
    try:
        DiscoveryConfig.from_environment()
    except EbayDiscoveryError:
        return False
    return True


def _taxonomy(client) -> tuple[dict[str, tuple[str, ...]], str]:
    try:
        return client.category_ancestry(), client.config.marketplace_id
    except (AttributeError, EbayDiscoveryError):
        return {}, getattr(getattr(client, "config", None), "marketplace_id", "EBAY_US")


def _safe_discovery_error(exc: Exception) -> str:
    if isinstance(exc, ValueError):
        return "The eBay search filters are invalid. Check the entered values."
    message = str(exc).casefold()
    if "not configured" in message or "ebay_discovery_env" in message:
        return "eBay discovery is not configured. Add matching environment credentials."
    if "authentication" in message and ("rejected" in message or "malformed" in message):
        return "eBay discovery authentication was rejected. Check the selected environment."
    if "http 4" in message:
        return "eBay discovery access was rejected. Check configuration and search filters."
    return "eBay discovery is temporarily unavailable. Try again later."


def _research_session(request: Request) -> str | None:
    value = request.cookies.get(RESEARCH_COOKIE)
    valid = value and len(value) == 32 and all(char in "0123456789abcdef" for char in value)
    return value if valid else None


def _research_key(item_id: str) -> str:
    return f"ebay:{item_id}"


def _ebay_listing(item_id: str) -> tuple[DealOpportunity, CostComponent]:
    """Ask eBay for one listing as it is now."""
    client = _discovery()
    ancestry, marketplace = _taxonomy(client)
    return normalize_ebay_item(
        client.get_item(item_id), category_ancestry=ancestry, marketplace_id=marketplace
    )


def _deal(request: Request, key: str) -> Callable[..., Candidate]:
    """Look up a deal to compare. What it returns works the deal out, also with other values."""
    kind, _, identity = key.partition(":")
    if kind == "manual":
        store = _store()
        plan = BuyingPlans(store).get(identity)
        records = Comparables(store).list(plan.prospect.prospect_id)
        return partial(from_plan, plan, records, as_of=_today())
    if kind == "ebay":
        found = research_store.evidence_set(_research_session(request), key, as_of=_today())
        return partial(from_listing, f"/deals/ebay/{identity}", *_ebay_listing(identity), found)
    raise LookupError("no such kind of deal")


def _comparable_from_fields(fields: dict[str, str], category: DealCategory) -> Comparable:
    event_date = date.fromisoformat(fields["event_date"]) if fields.get("event_date") else None
    return Comparable(
        evidence_type=ComparableType(fields.get("evidence_type", "")),
        source=fields.get("source", ""),
        price=DealMoney.of(fields.get("price", ""), fields.get("currency", "")),
        observed_date=date.fromisoformat(fields.get("observed_date", "")),
        condition=ComparableCondition(fields.get("condition", "unknown")),
        event_date=event_date,
        source_identity=SourceIdentity(fields.get("source_identity", "other")),
        source_reference_id=fields.get("source_reference_id"),
        title=fields.get("title"),
        source_url=fields.get("source_url"),
        notes=fields.get("notes"),
        category=category,
    )


@app.exception_handler(sqlite3.Error)
@app.exception_handler(RuntimeError)
async def database_error(request: Request, _exc: sqlite3.Error):
    return _render(
        request,
        "error.html",
        section="",
        title="Database unavailable",
        message=(
            "Flipper could not read the local inventory database. Check the path and try again."
        ),
        status_code=503,
    )


@app.exception_handler(StarletteHTTPException)
async def web_http_error(request: Request, exc: StarletteHTTPException):
    if not request.url.path.startswith(("/inventory", "/sales", "/deals")):
        return await http_exception_handler(request, exc)
    message = (
        "The requested local record does not exist."
        if exc.status_code == 404
        else "The request could not be completed."
    )
    return _render(
        request,
        "error.html",
        section="",
        title="Record not found" if exc.status_code == 404 else "Request error",
        message=message,
        status_code=exc.status_code,
    )


_password_verification_lock = threading.Lock()


def _verify_owner_password(config: web_security.WebSecurityConfig, password: str) -> bool:
    """Run one scrypt verification at a time to bound CPU and memory under login floods."""
    assert config.password_hash is not None
    with _password_verification_lock:
        return verify_password(password, config.password_hash)


def _render_login(request: Request, next_path: str, error: str | None = None, status_code=200):
    return templates.TemplateResponse(
        request,
        "login.html",
        {"title": "Sign in", "next_path": next_path, "error": error},
        status_code=status_code,
    )


@app.get(web_security.LOGIN_PATH, response_class=HTMLResponse)
def login_page(request: Request, next: str = ""):
    next_path = web_security.safe_next_path(next)
    if not request.state.auth_enabled or request.state.signed_in:
        return RedirectResponse(next_path, status_code=303)
    return _render_login(request, next_path)


@app.post(web_security.LOGIN_PATH)
async def login_submit(request: Request):
    config = web_security.current_config()
    if not config.auth_required:
        return RedirectResponse("/", status_code=303)
    fields = await _post_fields(request, strip=False)
    next_path = web_security.safe_next_path(fields.get("next"))
    throttle = web_security.login_throttle
    key = web_security.throttle_key(request)
    wait = throttle.retry_after(key)
    if wait > 0:
        response = _render_login(
            request,
            next_path,
            "Too many sign-in attempts. Wait a few minutes, then try again.",
            status_code=429,
        )
        response.headers["Retry-After"] = str(max(1, int(wait + 0.999)))
        return response
    # Unstripped, so the password verifies exactly as it was typed when hashed.
    password = fields.get("password", "")
    if not await run_in_threadpool(_verify_owner_password, config, password):
        throttle.record_failure(key)
        return _render_login(request, next_path, "Incorrect password.", status_code=401)
    throttle.record_success(key)
    codec = config.session_codec()
    response = RedirectResponse(next_path, status_code=303)
    web_security.set_session_cookie(response, config, codec, codec.issue())
    return response


@app.post(web_security.LOGOUT_PATH)
async def logout(request: Request):
    """Clear this browser's session. Reaching here already required a session and same origin."""
    response = RedirectResponse(web_security.LOGIN_PATH, status_code=303)
    web_security.clear_session_cookie(response, web_security.current_config())
    response.headers["Clear-Site-Data"] = '"cache"'
    return response


@app.get("/exports/{dataset}.csv")
def export_csv(request: Request, dataset: str):
    """Download a complete, read-only CSV projection of authoritative local records."""
    exporter = EXPORTS.get(dataset)
    if exporter is None:
        raise HTTPException(status_code=404, detail="Export not found")
    try:
        content = exporter(_store())
    except ExportError as exc:
        return _render(
            request,
            "error.html",
            section="",
            title="Export failed",
            message=f"No file was produced and no records were changed. {exc}",
            status_code=500,
        )
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="flipper-{dataset}.csv"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/analyze", response_class=HTMLResponse)
def analyze_page(request: Request):
    return _render(request, "analyze.html", section="deals", title="Analyze listings")


@app.get("/deals", response_class=HTMLResponse)
def deals_page(
    request: Request,
    q: str = "",
    category: str = "",
    minimum_price: str = "",
    maximum_price: str = "",
    condition: str = "",
    sort: str = "relevance",
    listing_status: str = "active",
    page: int = 1,
):
    store = _store()
    listing_mode = ListingResearchMode.from_query(listing_status)
    results = []
    links = ()
    error = None
    page = max(1, min(page, 100))
    selected_category = None
    if category:
        try:
            selected_category = normalize_category(category)
        except ValueError:
            error = "Choose a recognized Flipper category."
    if q and error is None and listing_mode is ListingResearchMode.ACTIVE:
        try:
            client = _discovery()
            body = client.search(
                q,
                category_id=next(
                    (key for key, value in EBAY_CATEGORY_MAP.items() if value == selected_category),
                    None,
                ),
                minimum_price=minimum_price or None,
                maximum_price=maximum_price or None,
                condition=condition or None,
                limit=24,
                offset=(page - 1) * 24,
            )
            ancestry, marketplace = _taxonomy(client)
            results.extend(
                normalize_search_results(
                    body, category_ancestry=ancestry, marketplace_id=marketplace
                )
            )
        except (EbayDiscoveryError, ValueError) as exc:
            error = _safe_discovery_error(exc)
    if listing_mode is ListingResearchMode.ACTIVE:
        if sort in {"price_asc", "price_desc"}:
            results.sort(key=lambda row: row[0].base_price.amount, reverse=sort.endswith("desc"))
        else:
            sort = "relevance"
    elif sort not in {"relevance", "price_asc", "price_desc"}:
        sort = "relevance"
    if listing_mode is ListingResearchMode.SOLD and q.strip():
        try:
            links = search_links(q)
        except ValueError as exc:
            error = str(exc)
    keys = tuple(f"ebay:{opportunity.source_listing_id}" for opportunity, _ in results)
    snapshots = store.latest_research_snapshots_by_opportunity(keys)
    card_scores = {}
    for key, (opportunity, shipping) in zip(keys, results, strict=True):
        frozen = snapshots.get(key)
        presentation = present_frozen_deal_score(frozen.payload) if frozen else None
        if presentation is None:
            evaluation, _ = analyze_deal(opportunity, shipping, {})
            evidence = research_store.evidence_set(_research_session(request), key, as_of=_today())
            presentation = present_deal_score(score_deal(opportunity, evaluation, evidence))
        card_scores[key] = presentation
    purchases = possible_purchases(store, as_of=_today())
    preserved = {
        "q": q,
        "category": category,
        "minimum_price": minimum_price,
        "maximum_price": maximum_price,
        "condition": condition,
        "sort": sort,
        "page": page,
    }
    preserved = {name: value for name, value in preserved.items() if value not in {"", 1}}
    return _render(
        request,
        "deals.html",
        section="deals",
        title="Deals",
        results=results,
        error=error,
        searched=bool(q) and listing_mode is ListingResearchMode.ACTIVE,
        listing_mode=listing_mode,
        listing_modes=ListingResearchMode,
        active_mode_url=f"/deals?{urlencode(preserved | {'listing_status': 'active'})}#search",
        sold_mode_url=f"/deals?{urlencode(preserved | {'listing_status': 'sold'})}#search",
        categories=DealCategory,
        q=q,
        category=category,
        minimum_price=minimum_price,
        maximum_price=maximum_price,
        condition=condition,
        sort=sort,
        page=page,
        card_scores=card_scores,
        can_search=_can_search_ebay(),
        links=links,
        watching=[row for row in purchases if row.is_open],
        decided=[row for row in purchases if not row.is_open],
        message=request.query_params.get("message", ""),
    )


@app.get("/deals/ebay/{item_id}", response_class=HTMLResponse)
def deal_detail(request: Request, item_id: str):
    values = dict(request.query_params)
    try:
        opportunity, shipping = _ebay_listing(item_id)
        evaluation, _ = analyze_deal(opportunity, shipping, values)
    except (EbayDiscoveryError, ValueError):
        return _render(
            request,
            "error.html",
            section="deals",
            title="Deal unavailable",
            message="The eBay opportunity could not be loaded or an assumption was invalid.",
            status_code=503,
        )
    research_rows = research_store.list(_research_session(request), _research_key(item_id))
    evidence = ComparableEvidenceSet(tuple(row.comparable for row in research_rows), as_of=_today())
    return _render(
        request,
        "deal_detail.html",
        section="deals",
        title="Deal analysis",
        opportunity=opportunity,
        shipping=shipping,
        evaluation=evaluation,
        values=values,
        detail_path=f"/deals/ebay/{item_id}",
        research_rows=research_rows,
        evidence=evidence,
        deal_score=score_deal(opportunity, evaluation, evidence),
        comparable_types=ComparableType,
        comparable_conditions=ComparableCondition,
        source_identities=SourceIdentity,
        today=_today().isoformat(),
        save_token=uuid4().hex,
    )


@app.get("/deals/compare", response_class=HTMLResponse)
def deal_compare(request: Request):
    query = request.query_params
    # Links from before possible purchases were stored name only eBay items.
    keys = query.getlist("opportunity_key") or [
        _research_key(item_id) for item_id in query.getlist("item_id")
    ]

    def page(status_code: int = 200, **context):
        return _render(
            request,
            "deal_compare.html",
            section="deals",
            title="Compare deals",
            status_code=status_code,
            **context,
        )

    if len(request.url.query) > 5_000:
        return page(400, error="These are more changes than one address can hold.")
    if len(set(keys)) != len(keys):
        return page(400, error="Choose each of them only once.")
    if not 2 <= len(keys) <= 4:
        return page(400, error="Choose two to four of them to compare.")
    candidates, columns, problems = [], [], []
    for index, key in enumerate(keys):
        number = key.partition(":")[2]
        try:
            work_out = _deal(request, key)
            candidate = work_out()
        except LookupError:
            problems.append(f"There is no possible purchase {number}.")
            continue
        except (EbayDiscoveryError, ValueError):
            problems.append(
                f"eBay did not return the listing {number}. It may have ended, or eBay cannot be "
                "reached right now."
            )
            continue
        fields = candidate.fields
        prefix = f"d{index}_"
        if any(name.startswith(prefix) for name in query):
            fields = {name: query.get(prefix + name, "") for name in ASSUMPTION_NAMES}
            try:
                candidate = work_out(fields)
                fields = candidate.fields
            except ValueError as exc:
                problems.append(
                    f"{candidate.title}: {exc}. Its saved assumptions count until that is "
                    "corrected."
                )
        candidates.append(candidate)
        columns.append((index, key, candidate, fields))
    return page(
        columns=columns,
        rows=side_by_side(candidates),
        differences=differences(candidates),
        problems=problems,
        is_changed=any(re.match(r"d\d_", name) for name in query),
        saved_address="/deals/compare?" + urlencode([("opportunity_key", key) for key in keys]),
        asks_ebay=any(key.startswith("ebay:") for key in keys),
    )


@app.get("/deals/history", response_class=HTMLResponse)
def research_history(request: Request):
    return _render(
        request,
        "research_history.html",
        section="research",
        title="Research history",
        snapshots=_store().list_research_snapshots(),
        sources=PROSPECT_SOURCES,
    )


@app.get("/deals/history/{snapshot_id}", response_class=HTMLResponse)
def research_snapshot_detail(request: Request, snapshot_id: str):
    store = _store()
    try:
        snapshot = store.get_research_snapshot(snapshot_id)
    except (ResearchSnapshotNotFoundError, SnapshotPayloadError):
        return _render(
            request,
            "error.html",
            section="research",
            title="Research snapshot unavailable",
            message="That saved research snapshot was not found or cannot be safely read.",
            status_code=404,
        )
    outcome = build_decision_outcome(store, snapshot, today=_today())
    return _render(
        request,
        "research_snapshot.html",
        section="research",
        title="Saved research snapshot",
        snapshot=snapshot,
        research=saved_research(snapshot),
        outcome=outcome,
        rows=comparisons(snapshot, outcome) if outcome.inventory else (),
    )


@app.post("/deals/ebay/{item_id}/snapshot")
async def ebay_snapshot_save(request: Request, item_id: str):
    fields = await _post_fields(request)
    path = f"/deals/ebay/{item_id}"
    key = _research_key(item_id)
    try:
        opportunity, shipping = _ebay_listing(item_id)
        snapshot = save_snapshot(
            _store(),
            key,
            opportunity,
            shipping,
            notes=None,
            values={name: fields.get(name, "") for name in ASSUMPTION_NAMES},
            evidence=research_store.evidence_set(_research_session(request), key, as_of=_today()),
            save_token=fields.get("save_token", ""),
        )
    except EbayDiscoveryError:
        return _redirect(path, error_message="eBay discovery is unavailable.")
    except (LookupError, TypeError, ValueError) as exc:
        return _redirect(path, error_message=str(exc))
    return _redirect(f"/deals/history/{snapshot.snapshot_id}", message="Research snapshot saved.")


@app.post("/deals/history/{snapshot_id}/link")
async def research_snapshot_link(request: Request, snapshot_id: str):
    fields = await _post_fields(request)
    try:
        snapshot = _store().link_research_snapshot(snapshot_id, fields.get("inventory_id", ""))
    except (
        InventoryNotFoundError,
        ResearchSnapshotNotFoundError,
        ResearchSnapshotValidationError,
    ) as exc:
        return _redirect(f"/deals/history/{snapshot_id}", error_message=str(exc))
    return _redirect(f"/deals/history/{snapshot.snapshot_id}", message="Inventory link saved.")


@app.post("/deals/ebay/{item_id}/comparables")
async def comparable_add(request: Request, item_id: str):
    fields = await _post_fields(request)
    session_id = _research_session(request) or uuid4().hex
    try:
        opportunity, _ = _ebay_listing(item_id)
        comparable = _comparable_from_fields(fields, opportunity.category)
        research_store.add(session_id, _research_key(item_id), comparable)
    except EbayDiscoveryError:
        return _redirect(f"/deals/ebay/{item_id}", error_message="eBay discovery is unavailable.")
    except (KeyError, TypeError, ValueError) as exc:
        return _redirect(f"/deals/ebay/{item_id}", error_message=str(exc))
    response = _redirect(f"/deals/ebay/{item_id}", message="Comparable added.")
    response.set_cookie(
        RESEARCH_COOKIE,
        session_id,
        httponly=True,
        samesite="strict",
        secure=request.state.secure_cookies,
    )
    return response


@app.post("/deals/ebay/{item_id}/comparables/{comparable_id}/edit")
async def comparable_edit(request: Request, item_id: str, comparable_id: str):
    fields = await _post_fields(request)
    session_id = _research_session(request)
    if not session_id:
        return _redirect(f"/deals/ebay/{item_id}", error_message="Comparable record was not found.")
    try:
        opportunity, _ = _ebay_listing(item_id)
        research_store.replace(
            session_id,
            _research_key(item_id),
            comparable_id,
            _comparable_from_fields(fields, opportunity.category),
        )
    except EbayDiscoveryError:
        return _redirect(f"/deals/ebay/{item_id}", error_message="eBay discovery is unavailable.")
    except (KeyError, LookupError, TypeError, ValueError) as exc:
        return _redirect(f"/deals/ebay/{item_id}", error_message=str(exc))
    return _redirect(f"/deals/ebay/{item_id}", message="Comparable updated.")


@app.post("/deals/ebay/{item_id}/comparables/{comparable_id}/remove")
async def comparable_remove(request: Request, item_id: str, comparable_id: str):
    await _post_fields(request)
    session_id = _research_session(request)
    try:
        if not session_id:
            raise LookupError("comparable record was not found")
        research_store.remove(session_id, _research_key(item_id), comparable_id)
    except LookupError as exc:
        return _redirect(f"/deals/ebay/{item_id}", error_message=str(exc))
    return _redirect(f"/deals/ebay/{item_id}", message="Comparable removed.")


@app.post("/deals/ebay/{item_id}/acquire")
async def deal_acquire(request: Request, item_id: str):
    fields = await _post_fields(request)
    required = {
        "acquisition_cost": "actual acquisition cost",
        "acquired_at": "actual acquisition date",
        "acquisition_source": "actual acquisition source",
    }
    missing = [label for name, label in required.items() if not fields.get(name)]
    if missing:
        return _redirect(f"/deals/ebay/{item_id}", error_message=f"Required: {', '.join(missing)}.")
    try:
        opportunity, _ = _ebay_listing(item_id)
        record = acquire_opportunity(
            _store(),
            opportunity,
            acquisition_cost=fields["acquisition_cost"],
            acquired_at=fields["acquired_at"],
            acquisition_source=fields["acquisition_source"],
        )
    except EbayDiscoveryError:
        return _redirect(f"/deals/ebay/{item_id}", error_message="eBay discovery is unavailable.")
    except (InventoryValidationError, ValueError) as exc:
        return _redirect(f"/deals/ebay/{item_id}", error_message=str(exc))
    return _redirect(f"/inventory/{record.inventory_id}", message="Acquisition recorded.")


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return _render(
        request,
        "settings.html",
        section="settings",
        title="Settings",
        ebay=(status := SellerOAuthConfig.connection_status_from_environment()),
        obstacle=ebay_account.connection_needs(status),
    )


@app.get("/ebay/listings", response_class=HTMLResponse)
def ebay_listings_page(request: Request, message: str = "", error_message: str = ""):
    """Show the owner's active listings beside the inventory. Nothing else needs this call."""
    return _ebay_listings_page(request, message=message, error_message=error_message)


def _ebay_listings_page(
    request: Request,
    *,
    entered: Mapping[str, str] | None = None,
    status_code: int = 200,
    **context,
):
    page = {"section": "ebay", "title": "eBay listings", "entered": entered or {}, **context}
    try:
        rows = ebay_account.listing_rows(_live_listing_results(_store()))
    except _NO_LISTINGS as exc:
        stop = ebay_account.obstacle(exc)
        return _render(
            request, "ebay_listings.html", obstacle=stop, status_code=stop.status_code, **page
        )
    return _render(
        request,
        "ebay_listings.html",
        obstacle=None,
        rows=rows,
        to_link=sum(row.can_link for row in rows),
        status_code=status_code,
        **page,
    )


@app.get("/ebay/orders", response_class=HTMLResponse)
def ebay_orders_page(request: Request, message: str = "", error_message: str = ""):
    """Show recent orders beside the books. Only the owner's click turns one into a sale."""
    page = {
        "section": "ebay",
        "title": "Import sales from eBay",
        "message": message,
        "error_message": error_message,
    }
    store = _store()
    try:
        reviewed = _live_order_review(store)
    except _NO_ORDERS as exc:
        stop = ebay_account.obstacle(exc)
        return _render(
            request, "ebay_orders.html", obstacle=stop, status_code=stop.status_code, **page
        )
    rows = ebay_account.order_rows(reviewed, store.list(), store.list_sales(include_voided=True))
    return _render(request, "ebay_orders.html", obstacle=None, rows=rows, **page)


@app.post("/ebay/orders/import")
async def ebay_order_import(request: Request):
    """Ask eBay again for the one chosen order line, and record it as a sale."""
    fields = await _post_fields(request)
    chosen = (fields.get("order_id", ""), fields.get("line_item_id", ""))
    store = _store()
    try:
        reviewed = _live_order_review(store) if all(chosen) else []
    except _NO_ORDERS as exc:
        return _redirect("/ebay/orders", error_message=ebay_account.nothing_changed(exc))
    selected = [
        review
        for review in reviewed
        if (review["order"].order_id, review["match"].line_item.line_item_id) == chosen
    ]
    if len(selected) != 1:
        return _redirect(
            "/ebay/orders",
            error_message="eBay no longer lists this order. Nothing was imported.",
        )
    order = selected[0]["order"]
    order = replace(
        order,
        line_items=(selected[0]["match"].line_item,),
        source_line_count=order.source_line_count or len(order.line_items),
    )
    known = {sale.sale_id for sale in store.list_sales()}
    try:
        result = import_ebay_sales([order], store)[0]
    except InventoryValidationError as exc:
        return _redirect("/ebay/orders", error_message=explain(exc))
    if result.sale is None:
        return _redirect("/ebay/orders", error_message=ebay_account.why_not_imported(result))
    sale_id = result.sale.sale_id
    if result.status is SaleImportStatus.ALREADY_IMPORTED:
        message = f"{sale_id} was already imported. Nothing was changed."
    elif sale_id in known:
        message = f"{sale_id} now shows price, shipping, and tax apart."
    else:
        message = f"Sale {sale_id} imported. Now enter what selling cost you."
    return _redirect(f"/sales/{sale_id}#content", message=message)


@app.post("/ebay/listings/sync")
async def ebay_listings_sync(request: Request):
    """Link every item whose Q-number is the custom label of an active listing."""
    await _post_fields(request)
    store = _store()
    try:
        summary = sync_listings(store, _live_listing_results(store))
    except _NO_LISTINGS as exc:
        return _redirect("/ebay/listings", error_message=ebay_account.nothing_changed(exc))
    except InventoryValidationError as exc:
        return _redirect("/ebay/listings", error_message=explain(exc))
    return _redirect("/ebay/listings", message=ebay_account.what_was_linked(summary))


@app.post("/ebay/listings/import")
async def ebay_listing_import(request: Request):
    """Add the item of a listing whose Q-number the inventory does not have."""
    fields = await _post_fields(request)
    store = _store()
    try:
        record, created = import_listing(
            store,
            _live_listing_results(store),
            item_id=fields.get("item_id", ""),
            sku=fields.get("sku", ""),
            source=fields.get("source"),
            acquired_at=fields.get("acquired_at"),
            acquisition_cost=fields.get("acquisition_cost"),
        )
    except _NO_LISTINGS as exc:
        return _redirect("/ebay/listings", error_message=ebay_account.nothing_changed(exc))
    except (InventoryValidationError, ValueError) as exc:
        return _ebay_listings_page(
            request, entered=fields, error_message=explain(exc), status_code=400
        )
    return _redirect(
        f"/inventory/{record.inventory_id}#content",
        message=(
            f"{record.inventory_id} is in your inventory now, and it is marked as listed."
            if created
            else f"{record.inventory_id} was in your inventory already. Nothing was changed."
        ),
    )

"""`users.list()` must forward exactly the selectors the caller passed.

Two defects motivated these tests, and both were invisible to every other test
because the wrapper kept working — it just sent the wrong body.

1. **Dropped selectors.** The generated model has carried `userIds`,
   `emailAddresses` and `organizationId` for a while, but the hand-written
   wrapper only forwarded the substring filters, so batch-by-id and exact-email
   lookup were unreachable through the documented entry point.

2. **Invented nulls.** The wrapper built its body with the generated
   `from_dict`, which passes all eight keys through `obj.get(...)`. Every field
   therefore landed in `model_fields_set`, and `to_dict()` emits the *nullable*
   ones as explicit nulls — so `users.list(email="x")` also sent
   `{"name": null, "createdAfter": null, "createdBefore": null,
   "organizationId": null}`. `"name": null` is not a no-op on this API: it means
   "match users with no name", so the call silently applied a filter the caller
   never asked for.

Asserted at the request-body boundary, since that is the only layer where
"the argument was dropped" and "a null was invented" are observable.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from torii_backend.client import UsersClient
from torii_backend.generated import ApiClient


class _RecordingApi:
    """Captures the search body instead of performing a request."""

    def __init__(self) -> None:
        self.search_body: Any = None
        self.limit: Any = None
        self.cursor: Any = None

    def search_users(
        self,
        *,
        limit: Any = None,
        cursor: Any = None,
        server_user_search_request: Any = None,
    ) -> str:
        self.limit = limit
        self.cursor = cursor
        self.search_body = server_user_search_request
        return "page"


_SERIALIZER = ApiClient()


def _wire(api: _RecordingApi) -> dict[str, Any]:
    """The JSON body as it actually leaves the process.

    `sanitize_for_serialization` is what the generated operation runs on the body
    model, so this is the real payload — asserting the model's `to_dict()` instead
    would compare UUID objects and hide the str coercion.
    """
    return _SERIALIZER.sanitize_for_serialization(api.search_body)


def test_batch_by_id_reaches_the_wire() -> None:
    api = _RecordingApi()
    ids = [uuid4(), uuid4()]

    UsersClient(api).list(user_ids=ids)

    assert _wire(api) == {"userIds": [str(i) for i in ids]}


def test_user_ids_accept_plain_strings_too() -> None:
    api = _RecordingApi()
    raw = "01931a73-8b00-7000-8000-000000000000"

    UsersClient(api).list(user_ids=[raw])

    assert _wire(api) == {"userIds": [raw]}


def test_exact_email_lookup_is_distinct_from_the_substring_filter() -> None:
    api = _RecordingApi()

    UsersClient(api).list(email_addresses=["Chef@Acme.example"])

    # Forwarded verbatim: the server does the case-insensitive exact match, and
    # normalizing here would hide an address the caller actually typed.
    assert _wire(api) == {"emailAddresses": ["Chef@Acme.example"]}


def test_organization_filter_reaches_the_wire() -> None:
    api = _RecordingApi()
    org = uuid4()

    UsersClient(api).list(organization_id=org)

    assert _wire(api) == {"organizationId": str(org)}


def test_selectors_combine_and_omit_what_was_not_passed() -> None:
    api = _RecordingApi()
    org = UUID("01931a74-1234-7000-8000-000000000000")

    UsersClient(api).list(
        user_ids=["01931a73-8b00-7000-8000-000000000000"],
        email_addresses=["a@b.example"],
        email="partial",
        statuses=["active"],
        organization_id=org,
        limit=50,
    )

    # Every passed selector present; nothing else invented. `limit` is a query
    # param, so it must NOT appear in the body.
    assert _wire(api) == {
        "userIds": ["01931a73-8b00-7000-8000-000000000000"],
        "emailAddresses": ["a@b.example"],
        "email": "partial",
        "statuses": ["active"],
        "organizationId": str(org),
    }
    assert api.limit == 50


def test_an_empty_id_list_is_forwarded_not_dropped() -> None:
    api = _RecordingApi()

    UsersClient(api).list(user_ids=[])

    # The server documents an empty selector as "matches nobody". Dropping it
    # would silently widen the query to every user, which is the dangerous
    # direction for a caller reconciling a set.
    assert _wire(api) == {"userIds": []}


def test_no_arguments_sends_an_empty_body() -> None:
    api = _RecordingApi()

    UsersClient(api).list()

    # Not `{"name": None, ...}`. See defect 2 in the module docstring.
    assert _wire(api) == {}


def test_a_single_filter_does_not_drag_nulls_along() -> None:
    api = _RecordingApi()

    UsersClient(api).list(email="partial")

    # The regression that mattered most: a null `name` here means "users with no
    # name", so the caller's email search would have missed every named user.
    assert _wire(api) == {"email": "partial"}


def test_an_explicit_none_name_still_selects_users_with_no_name() -> None:
    """`name` is tri-state: omitted, a string, or an explicit null.

    Filtering the payload on `is not None` (as every other field is) would have made
    this filter unreachable from the SDK — the fix for defect 2 would have traded a
    wrong default for a missing capability. The server defines an explicit null here
    as `name IS NULL`, so it has to survive to the wire.
    """
    api = _RecordingApi()

    UsersClient(api).list(name=None)

    assert _wire(api) == {"name": None}


def test_omitting_name_is_distinguishable_from_passing_none() -> None:
    """The pairing that makes the test above mean something.

    Asserted together because either alone is satisfiable by a broken
    implementation: always-send passes the None case, always-drop passes this one.
    """
    omitted = _RecordingApi()
    UsersClient(omitted).list(email="a@b.com")

    explicit = _RecordingApi()
    UsersClient(explicit).list(email="a@b.com", name=None)

    assert _wire(omitted) == {"email": "a@b.com"}
    assert _wire(explicit) == {"email": "a@b.com", "name": None}

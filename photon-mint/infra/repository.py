from typing import Protocol

from domain.models import Card, Pocket, RecurringItem, Transaction, TxSource, User, Workspace


class Repository(Protocol):
    async def health(self) -> bool: ...

    async def get_user_by_email(self, email: str) -> User | None: ...

    async def get_workspace_by_owner(self, owner_user_id: str) -> Workspace | None: ...

    async def get_user_and_workspace_by_email(
        self,
        email: str,
    ) -> tuple[User, Workspace] | None: ...

    async def get_user_and_workspace_by_inbox_token(
        self,
        inbox_token: str,
    ) -> tuple[User, Workspace] | None: ...

    async def update_workspace_allowed_senders(
        self,
        workspace_id: str,
        allowed_senders_json: str,
    ) -> None: ...

    async def provision_user(self, email: str) -> tuple[User, Workspace]: ...

    async def get_pocket(
        self,
        pocket_id: str,
        workspace_id: str,
    ) -> Pocket | None: ...

    async def create_card(
        self,
        workspace_id: str,
        name: str,
        institution: str,
        color_hex: str,
        include_in_total: bool,
        pockets: list[tuple[str, int]],
        match_hints: str = "",
    ) -> Card: ...

    async def update_card(
        self,
        card_id: str,
        workspace_id: str,
        name: str,
        institution: str,
        color_hex: str,
        include_in_total: bool,
        sort_order: int,
        is_archived: bool,
        match_hints: str = "",
    ) -> None: ...

    async def archive_card(
        self,
        card_id: str,
        workspace_id: str,
        archive: bool,
    ) -> None: ...

    async def add_pocket(
        self,
        card_id: str,
        workspace_id: str,
        currency: str,
        opening_balance_minor: int,
    ) -> Pocket: ...

    async def archive_pocket(
        self,
        pocket_id: str,
        workspace_id: str,
        archive: bool,
    ) -> None: ...

    async def reconcile_pocket(
        self,
        pocket_id: str,
        workspace_id: str,
        user_id: str,
        target_balance_minor: int,
        tx_date: str,
        note: str,
    ) -> Transaction | None: ...

    async def create_expense(
        self,
        workspace_id: str,
        user_id: str,
        pocket_id: str,
        amount_minor: int,
        original_amount_minor: int | None,
        original_currency: str | None,
        tx_date: str,
        note: str,
        category_id: str | None,
        source: str = TxSource.WEB,
    ) -> Transaction: ...

    async def create_income(
        self,
        workspace_id: str,
        user_id: str,
        pocket_id: str,
        amount_minor: int,
        tx_date: str,
        note: str,
        category_id: str | None,
        source: str = TxSource.WEB,
    ) -> Transaction: ...

    async def create_transfer(
        self,
        workspace_id: str,
        user_id: str,
        source_pocket_id: str,
        dest_pocket_id: str,
        out_amount_minor: int,
        in_amount_minor: int,
        tx_date: str,
        note: str,
    ) -> list[Transaction]: ...

    async def get_transaction(
        self,
        tx_id: str,
        workspace_id: str,
    ) -> Transaction | None: ...

    async def get_transfer_pair(
        self,
        group_id: str,
        workspace_id: str,
    ) -> list[Transaction]: ...

    async def edit_transaction(
        self,
        tx_id: str,
        workspace_id: str,
        amount_minor: int,
        pocket_id: str,
        tx_date: str,
        category_id: str | None,
        note: str,
        original_amount_minor: int | None = None,
        original_currency: str | None = None,
    ) -> None: ...

    async def edit_transfer_pair(
        self,
        group_id: str,
        workspace_id: str,
        out_amount_minor: int,
        in_amount_minor: int,
        tx_date: str,
        note: str,
    ) -> None: ...

    async def delete_transaction(
        self,
        tx_id: str,
        workspace_id: str,
    ) -> None: ...

    async def delete_transfer_pair(
        self,
        group_id: str,
        workspace_id: str,
    ) -> None: ...

    async def list_cards_with_pockets(self, workspace_id: str) -> list[Card]: ...

    async def list_archived_cards(self, workspace_id: str) -> list[Card]: ...

    async def list_pocket_currencies(self, workspace_id: str) -> list[str]: ...

    async def recent_transactions(
        self,
        workspace_id: str,
        limit: int,
    ) -> list[dict]: ...

    async def list_transactions(
        self,
        workspace_id: str,
        date_from: str,
        date_to: str,
        pocket_id: str | None = None,
        category_id: str | None = None,
        kind: str | None = None,
        search: str | None = None,
        card_id: str | None = None,
    ) -> list[dict]: ...

    async def month_rows(
        self,
        workspace_id: str,
        date_from: str,
        date_to: str,
    ) -> list[dict]: ...

    async def list_categories(self, workspace_id: str) -> list[dict]: ...

    async def list_archived_categories(self, workspace_id: str) -> list[dict]: ...

    async def upsert_fx_rates(
        self,
        rows: list[tuple[(str, str, float, str)]],
    ) -> None: ...

    async def all_fx_rates(self) -> list[dict]: ...

    async def latest_fx_rates(self) -> list[dict]: ...

    async def latest_fx_meta(self) -> dict | None: ...

    async def latest_fx_meta_for_date(self, rate_date: str) -> dict | None: ...

    async def has_fx_rates(self, rate_date: str) -> bool: ...

    async def update_user_preferences(
        self,
        user_id: str,
        display_currency: str,
        timezone: str,
    ) -> None: ...

    async def create_category(
        self,
        workspace_id: str,
        name: str,
        kind: str,
    ) -> None: ...

    async def update_category(
        self,
        category_id: str,
        workspace_id: str,
        name: str,
        kind: str,
        is_archived: bool,
    ) -> None: ...

    async def delete_category(
        self,
        category_id: str,
        workspace_id: str,
    ) -> None: ...

    async def create_tag(
        self,
        workspace_id: str,
        name: str,
        color_hex: str,
    ) -> None: ...

    async def update_tag(
        self,
        tag_id: str,
        workspace_id: str,
        name: str,
        color_hex: str,
    ) -> None: ...

    async def delete_tag(
        self,
        tag_id: str,
        workspace_id: str,
    ) -> None: ...

    async def list_tags(self, workspace_id: str) -> list[dict]: ...

    async def export_rows(self, workspace_id: str) -> list[dict]: ...

    async def backup_tables(self, workspace_id: str) -> dict: ...

    async def create_recurring_item(
        self,
        workspace_id: str,
        pocket_id: str,
        category_id: str | None,
        name: str,
        billing_amount_minor: int,
        billing_currency: str,
        interval_unit: str,
        interval_count: int,
        next_due_date: str,
        auto_confirm: bool,
        metadata_json: str,
        tag_ids: list[str],
        notify_days_before: int | None = None,
    ) -> str: ...

    async def update_recurring_item(
        self,
        item_id: str,
        workspace_id: str,
        pocket_id: str,
        category_id: str | None,
        name: str,
        billing_amount_minor: int,
        billing_currency: str,
        interval_unit: str,
        interval_count: int,
        next_due_date: str,
        auto_confirm: bool,
        is_active: bool,
        metadata_json: str,
        tag_ids: list[str],
        notify_days_before: int | None = None,
    ) -> None: ...

    async def delete_recurring_item(
        self,
        item_id: str,
        workspace_id: str,
    ) -> None: ...

    async def toggle_recurring_auto(
        self,
        item_id: str,
        workspace_id: str,
        auto_confirm: bool,
    ) -> None: ...

    async def set_recurring_active(
        self,
        item_id: str,
        workspace_id: str,
        is_active: bool,
    ) -> None: ...

    async def list_referenced_recurring_ids(self, workspace_id: str) -> set[str]: ...

    async def list_recurring_items(
        self,
        workspace_id: str,
        tag_id: str | None = None,
        include_tags: bool = True,
    ) -> list[RecurringItem]: ...

    async def load_dashboard_snapshot(
        self,
        workspace_id: str,
        date_from: str,
        date_to: str,
        recent_limit: int = 10,
    ) -> dict: ...

    async def load_transactions_snapshot(
        self,
        workspace_id: str,
        date_from: str,
        date_to: str,
        pocket_id: str | None = None,
        category_id: str | None = None,
        kind: str | None = None,
        search: str | None = None,
        card_id: str | None = None,
    ) -> dict: ...

    async def load_recurring_snapshot(
        self,
        workspace_id: str,
        tag_id: str | None = None,
    ) -> dict: ...

    async def load_settings_snapshot(self, workspace_id: str) -> dict: ...

    async def load_quick_add_snapshot(self, workspace_id: str) -> dict: ...

    async def due_recurring_items(
        self,
        workspace_id: str,
        workspace_today: str,
    ) -> list[dict]: ...

    async def workspaces_with_timezones(self) -> list[dict]: ...

    async def run_batch(self, statements: list[tuple[str, list]]) -> list[int]: ...

    async def update_recurring_due(
        self,
        item_id: str,
        workspace_id: str,
        new_due: str,
    ) -> None: ...

    async def pending_transactions(self, workspace_id: str) -> list[dict]: ...

    async def confirm_pending(
        self,
        tx_id: str,
        workspace_id: str,
        amount_minor: int,
        pocket_id: str,
        tx_date: str,
        category_id: str | None,
        note: str,
        kind: str = "expense",
    ) -> bool: ...

    async def skip_pending(
        self,
        tx_id: str,
        workspace_id: str,
    ) -> None: ...

    async def cancel_recurring_pending(
        self,
        tx_id: str,
        workspace_id: str,
    ) -> None: ...

    async def upcoming_recurring_for_notification(
        self,
        workspace_id: str,
        workspace_today: str,
    ) -> list[dict]: ...

    async def mark_recurring_notified(
        self,
        item_id: str,
        workspace_id: str,
        due_date: str,
    ) -> None: ...

    async def get_processed_email(
        self,
        workspace_id: str,
        message_id: str,
    ) -> dict | None: ...

    async def record_processed_email(
        self,
        workspace_id: str,
        message_id: str,
        sender: str,
        subject: str,
        status: str,
        reason: str,
        extracted_json: str = "{}",
    ) -> bool: ...

    async def record_parsed_receipt(
        self,
        workspace_id: str,
        user_id: str,
        pocket_id: str,
        category_id: str | None,
        kind: str,
        amount_minor: int,
        original_amount_minor: int | None,
        original_currency: str | None,
        tx_date: str,
        note: str,
        message_id: str,
        sender: str,
        subject: str,
        reason: str,
        extracted_json: str,
    ) -> bool: ...

    async def list_recent_processed_emails(
        self,
        workspace_id: str,
        limit: int = 15,
    ) -> list[dict]: ...

    async def list_duplicate_candidates(
        self,
        workspace_id: str,
        date_from: str,
        date_to: str,
    ) -> list[dict]: ...

    async def upsert_push_subscription(
        self,
        workspace_id: str,
        user_id: str,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_agent: str,
        max_subscriptions: int | None = None,
    ) -> bool: ...

    async def delete_push_subscription_by_endpoint(
        self,
        workspace_id: str,
        user_id: str,
        endpoint: str,
    ) -> None: ...

    async def delete_push_subscription_by_id(
        self,
        sub_id: str,
        workspace_id: str,
    ) -> None: ...

    async def list_push_subscriptions(self, workspace_id: str) -> list[dict]: ...

    async def count_push_subscriptions(self, workspace_id: str) -> int: ...

    async def touch_push_subscription_last_used(
        self,
        sub_id: str,
        workspace_id: str,
    ) -> None: ...

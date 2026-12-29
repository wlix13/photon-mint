import secrets
import uuid

from domain.errors import DuplicateCurrency, InsufficientBalance, NotFound, PocketInUse
from domain.models import (
    Card,
    DomainValidationError,
    Pocket,
    RecurringItem,
    Transaction,
    TxKind,
    TxSource,
    User,
    Workspace,
)

from infra import statements as stmt


def _pocket_from_row(row: dict) -> Pocket:
    return Pocket(
        id=row["id"],
        card_id=row["card_id"],
        currency=row["currency"],
        opening_balance_minor=row["opening_balance_minor"],
        is_archived=bool(row["is_archived"]),
        balance_minor=row["balance_minor"],
        card_name=row["card_name"],
        workspace_id=row["workspace_id"],
    )


def _transaction_from_row(row: dict) -> Transaction:
    return Transaction(
        id=row["id"],
        workspace_id=row["workspace_id"],
        pocket_id=row["pocket_id"],
        category_id=row["category_id"],
        kind=row["kind"],
        amount_minor=row["amount_minor"],
        currency=row["currency"],
        original_amount_minor=row["original_amount_minor"],
        original_currency=row["original_currency"],
        tx_date=row["tx_date"],
        transfer_group_id=row["transfer_group_id"],
        recurring_id=row["recurring_id"],
        note=row["note"],
        status=row["status"],
        source=row["source"],
    )


def _build_recurring_items(rows: list[dict], tag_rows: list[dict]) -> list[RecurringItem]:
    tags_by_item: dict[str, list[dict]] = {}
    for row in tag_rows:
        tags_by_item.setdefault(
            row["recurring_item_id"],
            [],
        ).append(
            {
                "id": row["tag_id"],
                "name": row["name"],
                "color_hex": row["color_hex"],
            }
        )
    return [
        RecurringItem(
            id=row["id"],
            workspace_id=row["workspace_id"],
            pocket_id=row["pocket_id"],
            category_id=row["category_id"],
            name=row["name"],
            billing_amount_minor=row["billing_amount_minor"],
            billing_currency=row["billing_currency"],
            interval_unit=row["interval_unit"],
            interval_count=row["interval_count"],
            next_due_date=row["next_due_date"],
            auto_confirm=bool(row["auto_confirm"]),
            is_active=bool(row["is_active"]),
            metadata_json=row["metadata_json"],
            notify_days_before=row.get("notify_days_before"),
            pocket_currency=row["pocket_currency"],
            card_name=row["card_name"],
            tags=tags_by_item.get(
                row["id"],
                [],
            ),
        )
        for row in rows
    ]


def _with_ref_count(rows: list[dict]) -> list[dict]:
    return [
        {**row, "ref_count": int(row["tx_count"]) + int(row["recurring_count"])} for row in rows
    ]


def _default_id() -> str:
    return str(uuid.uuid4())


def _default_token() -> str:
    return secrets.token_hex(16)


class BaseSqlRepository:
    def __init__(
        self,
        *,
        id_factory=None,
        token_factory=None,
    ) -> None:
        self._id_factory = id_factory or _default_id
        self._token_factory = token_factory or _default_token

    async def _first(self, sql: str, params: list) -> dict | None:
        raise NotImplementedError

    async def _all(self, sql: str, params: list) -> list[dict]:
        raise NotImplementedError

    async def _run(self, sql: str, params: list) -> int:
        raise NotImplementedError

    async def _batch(self, statements: list[tuple[str, list]]) -> list[int]:
        raise NotImplementedError

    async def _batch_read(self, statements: list[tuple[str, list]]) -> list[list[dict]]:
        raise NotImplementedError

    def _is_unique_violation(self, exc: Exception) -> bool:
        raise NotImplementedError

    def _is_provisioning_constraint_error(self, exc: Exception) -> bool:
        raise NotImplementedError

    def new_id(self) -> str:
        return self._id_factory()

    async def health(self) -> bool:
        raise NotImplementedError

    async def get_user_by_email(self, email: str) -> User | None:
        row = await self._first(*stmt.select_user_by_email(email))
        if row is None:
            return None
        return User(
            id=row["id"],
            email=row["email"],
            display_currency=row["display_currency"],
            timezone=row["timezone"],
        )

    async def get_workspace_by_owner(self, owner_user_id: str) -> Workspace | None:
        row = await self._first(*stmt.select_workspace_by_owner(owner_user_id))
        if row is None:
            return None
        return Workspace(
            id=row["id"],
            name=row["name"],
            owner_user_id=row["owner_user_id"],
            inbox_token=row["inbox_token"],
            allowed_senders_json=row.get("allowed_senders_json", "[]"),
        )

    async def get_user_and_workspace_by_email(
        self,
        email: str,
    ) -> tuple[User, Workspace] | None:
        row = await self._first(*stmt.select_user_and_workspace_by_email(email))
        if row is None:
            return None
        return (
            User(
                id=row["user_id"],
                email=row["email"],
                display_currency=row["display_currency"],
                timezone=row["timezone"],
            ),
            Workspace(
                id=row["workspace_id"],
                name=row["workspace_name"],
                owner_user_id=row["owner_user_id"],
                inbox_token=row["inbox_token"],
                allowed_senders_json=row.get("allowed_senders_json", "[]"),
            ),
        )

    async def get_user_and_workspace_by_inbox_token(
        self,
        inbox_token: str,
    ) -> tuple[User, Workspace] | None:
        row = await self._first(*stmt.select_workspace_and_owner_by_inbox_token(inbox_token))
        if row is None:
            return None
        return (
            User(
                id=row["user_id"],
                email=row["email"],
                display_currency=row["display_currency"],
                timezone=row["timezone"],
            ),
            Workspace(
                id=row["workspace_id"],
                name=row["workspace_name"],
                owner_user_id=row["owner_user_id"],
                inbox_token=row["inbox_token"],
                allowed_senders_json=row.get("allowed_senders_json", "[]"),
            ),
        )

    async def update_workspace_allowed_senders(
        self,
        workspace_id: str,
        allowed_senders_json: str,
    ) -> None:
        await self._run(*stmt.update_workspace_allowed_senders(workspace_id, allowed_senders_json))

    def _workspace_seed_statements(
        self,
        user_id: str,
        inbox_token: str,
    ) -> list[tuple[str, list]]:
        return (
            [stmt.insert_workspace(user_id, user_id, inbox_token)]
            + [
                stmt.insert_category(
                    self.new_id(),
                    user_id,
                    name,
                    kind,
                )
                for name, kind in stmt.SEED_CATEGORIES
            ]
            + [
                stmt.insert_recurring_tag(
                    self.new_id(),
                    user_id,
                    name,
                    color,
                )
                for name, color in stmt.SEED_RECURRING_TAGS
            ]
        )

    async def provision_user(self, email: str) -> tuple[User, Workspace]:
        user_id = self.new_id()
        inbox_token = self._token_factory()
        try:
            await self._batch(
                [stmt.insert_user(user_id, email)]
                + self._workspace_seed_statements(user_id, inbox_token)
            )
        except Exception as e:
            if not self._is_provisioning_constraint_error(e):
                raise
        user = await self.get_user_by_email(email)
        assert user is not None
        workspace = await self.get_workspace_by_owner(user.id)
        if workspace is None:
            try:
                await self._batch(self._workspace_seed_statements(user.id, self._token_factory()))
            except Exception as e:
                if not self._is_provisioning_constraint_error(e):
                    raise
            workspace = await self.get_workspace_by_owner(user.id)
        assert workspace is not None
        return user, workspace

    async def get_pocket(
        self,
        pocket_id: str,
        workspace_id: str,
    ) -> Pocket | None:
        row = await self._first(*stmt.select_pocket(pocket_id, workspace_id))
        return _pocket_from_row(row) if row is not None else None

    async def create_card(
        self,
        workspace_id: str,
        name: str,
        institution: str,
        color_hex: str,
        include_in_total: bool,
        pockets: list[tuple[str, int]],
        match_hints: str = "",
    ) -> Card:
        card_id = self.new_id()
        statements = [
            stmt.insert_card(
                card_id,
                workspace_id,
                name,
                institution,
                color_hex,
                include_in_total,
                match_hints,
            )
        ]
        pocket_ids: list[str] = []
        for currency, opening_minor in pockets:
            pocket_id = self.new_id()
            pocket_ids.append(pocket_id)
            statements.append(
                stmt.insert_pocket(
                    pocket_id,
                    card_id,
                    currency,
                    opening_minor,
                )
            )
        try:
            await self._batch(statements)
        except Exception as e:
            if self._is_unique_violation(e):
                raise DuplicateCurrency("") from e
            raise
        card = Card(
            id=card_id,
            workspace_id=workspace_id,
            name=name,
            institution=institution,
            color_hex=color_hex,
            include_in_total=include_in_total,
            sort_order=0,
            is_archived=False,
            match_hints=match_hints,
        )
        for pocket_id, (currency, opening_minor) in zip(
            pocket_ids,
            pockets,
            strict=True,
        ):
            card.pockets.append(
                Pocket(
                    id=pocket_id,
                    card_id=card_id,
                    currency=currency,
                    opening_balance_minor=opening_minor,
                    is_archived=False,
                    balance_minor=opening_minor,
                    card_name=name,
                    workspace_id=workspace_id,
                )
            )
        return card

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
    ) -> None:
        sql, params = stmt.update_card(
            card_id,
            workspace_id,
            name,
            institution,
            color_hex,
            include_in_total,
            sort_order,
            is_archived,
            match_hints,
        )
        if await self._run(sql, params) == 0:
            raise NotFound("card")

    async def archive_card(
        self,
        card_id: str,
        workspace_id: str,
        archive: bool,
    ) -> None:
        sql, params = stmt.update_card_archive(card_id, workspace_id, archive)
        if await self._run(sql, params) == 0:
            if archive:
                names = [
                    row["name"]
                    for row in await self._all(
                        *stmt.select_active_recurring_names_on_card(card_id, workspace_id)
                    )
                ]
                if names:
                    raise PocketInUse(names)
            if await self._first(*stmt.select_card(card_id, workspace_id)) is None:
                raise NotFound("card")

    async def add_pocket(
        self,
        card_id: str,
        workspace_id: str,
        currency: str,
        opening_balance_minor: int,
    ) -> Pocket:
        if await self._first(*stmt.select_card(card_id, workspace_id)) is None:
            raise NotFound("card")
        pocket_id = self.new_id()
        try:
            await self._batch(
                [
                    stmt.insert_pocket(
                        pocket_id,
                        card_id,
                        currency,
                        opening_balance_minor,
                    )
                ]
            )
        except Exception as e:
            if self._is_unique_violation(e):
                raise DuplicateCurrency(currency) from e
            raise
        pocket = await self.get_pocket(pocket_id, workspace_id)
        assert pocket is not None
        return pocket

    async def archive_pocket(
        self,
        pocket_id: str,
        workspace_id: str,
        archive: bool,
    ) -> None:
        sql, params = stmt.update_pocket_archive(archive, pocket_id, workspace_id)
        try:
            changes = await self._run(sql, params)
        except Exception as e:
            if not archive and self._is_unique_violation(e):
                pocket = await self.get_pocket(pocket_id, workspace_id)
                currency = pocket.currency if pocket is not None else ""
                raise DuplicateCurrency(currency) from e
            raise
        if changes == 0:
            names = [
                row["name"]
                for row in await self._all(
                    *stmt.select_active_recurring_names_on_pocket(pocket_id, workspace_id)
                )
            ]
            if names:
                raise PocketInUse(names)
            if await self.get_pocket(pocket_id, workspace_id) is None:
                raise NotFound("pocket")

    async def reconcile_pocket(
        self,
        pocket_id: str,
        workspace_id: str,
        user_id: str,
        target_balance_minor: int,
        tx_date: str,
        note: str,
    ) -> Transaction | None:
        pocket = await self.get_pocket(pocket_id, workspace_id)
        if pocket is None:
            raise NotFound("pocket")
        delta = target_balance_minor - pocket.balance_minor
        if delta == 0:
            return None
        tx_id = self.new_id()
        resolved_note = note or "Balance reconciliation"
        sql, params = stmt.insert_adjustment(
            tx_id, workspace_id, user_id, pocket_id, delta, tx_date, resolved_note
        )
        if await self._run(sql, params) == 0:
            current = await self.get_pocket(pocket_id, workspace_id)
            assert current is not None
            raise InsufficientBalance(current.card_name, current.currency, current.balance_minor)
        return Transaction(
            id=tx_id,
            workspace_id=workspace_id,
            pocket_id=pocket_id,
            kind=TxKind.ADJUSTMENT,
            amount_minor=delta,
            currency=pocket.currency,
            original_amount_minor=None,
            original_currency=None,
            tx_date=tx_date,
            transfer_group_id=None,
            recurring_id=None,
            note=resolved_note,
            status="confirmed",
            source=TxSource.WEB,
        )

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
    ) -> Transaction:
        pocket = await self.get_pocket(pocket_id, workspace_id)
        if pocket is None:
            raise NotFound("pocket")
        tx_id = self.new_id()
        sql, params = stmt.insert_expense(
            tx_id,
            workspace_id,
            user_id,
            category_id,
            amount_minor,
            pocket_id,
            original_amount_minor,
            original_currency,
            tx_date,
            note,
            source,
        )
        if await self._run(sql, params) == 0:
            raise InsufficientBalance(pocket.card_name, pocket.currency, pocket.balance_minor)
        return Transaction(
            id=tx_id,
            workspace_id=workspace_id,
            pocket_id=pocket_id,
            kind=TxKind.EXPENSE,
            amount_minor=amount_minor,
            currency=pocket.currency,
            original_amount_minor=original_amount_minor,
            original_currency=original_currency,
            tx_date=tx_date,
            transfer_group_id=None,
            recurring_id=None,
            note=note,
            status="confirmed",
            source=source,
        )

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
    ) -> Transaction:
        pocket = await self.get_pocket(pocket_id, workspace_id)
        if pocket is None:
            raise NotFound("pocket")
        tx_id = self.new_id()
        sql, params = stmt.insert_income(
            tx_id,
            workspace_id,
            user_id,
            category_id,
            amount_minor,
            pocket_id,
            tx_date,
            note,
            source,
        )
        if await self._run(sql, params) == 0:
            raise NotFound("pocket")
        return Transaction(
            id=tx_id,
            workspace_id=workspace_id,
            pocket_id=pocket_id,
            kind=TxKind.INCOME,
            amount_minor=amount_minor,
            currency=pocket.currency,
            original_amount_minor=None,
            original_currency=None,
            tx_date=tx_date,
            transfer_group_id=None,
            recurring_id=None,
            note=note,
            status="confirmed",
            source=source,
        )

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
    ) -> list[Transaction]:
        source = await self.get_pocket(source_pocket_id, workspace_id)
        if source is None:
            raise NotFound("pocket")
        dest = await self.get_pocket(dest_pocket_id, workspace_id)
        if dest is None:
            raise NotFound("pocket")
        tx_id_out = self.new_id()
        tx_id_in = self.new_id()
        group_id = self.new_id()
        sql, params = stmt.insert_transfer(
            tx_id_out,
            tx_id_in,
            group_id,
            workspace_id,
            user_id,
            source_pocket_id,
            dest_pocket_id,
            out_amount_minor,
            in_amount_minor,
            tx_date,
            note,
        )
        if await self._run(sql, params) != 2:
            raise InsufficientBalance(source.card_name, source.currency, source.balance_minor)
        return [
            Transaction(
                id=tx_id_out,
                workspace_id=workspace_id,
                pocket_id=source_pocket_id,
                kind=TxKind.TRANSFER_OUT,
                amount_minor=out_amount_minor,
                currency=source.currency,
                original_amount_minor=None,
                original_currency=None,
                tx_date=tx_date,
                transfer_group_id=group_id,
                recurring_id=None,
                note=note,
                status="confirmed",
                source=TxSource.WEB,
            ),
            Transaction(
                id=tx_id_in,
                workspace_id=workspace_id,
                pocket_id=dest_pocket_id,
                kind=TxKind.TRANSFER_IN,
                amount_minor=in_amount_minor,
                currency=dest.currency,
                original_amount_minor=None,
                original_currency=None,
                tx_date=tx_date,
                transfer_group_id=group_id,
                recurring_id=None,
                note=note,
                status="confirmed",
                source=TxSource.WEB,
            ),
        ]

    async def get_transaction(
        self,
        tx_id: str,
        workspace_id: str,
    ) -> Transaction | None:
        row = await self._first(*stmt.select_transaction(tx_id, workspace_id))
        return _transaction_from_row(row) if row is not None else None

    async def get_transfer_pair(
        self,
        group_id: str,
        workspace_id: str,
    ) -> list[Transaction]:
        rows = await self._all(*stmt.select_transfer_pair(group_id, workspace_id))
        return [_transaction_from_row(row) for row in rows]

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
    ) -> None:
        tx = await self.get_transaction(tx_id, workspace_id)
        if tx is None:
            raise NotFound("transaction")
        if tx.transfer_group_id is not None:
            raise DomainValidationError("kind", "Transfers must be edited as a pair")
        sql, params = stmt.edit_transaction(
            tx_id,
            workspace_id,
            amount_minor,
            pocket_id,
            tx_date,
            category_id,
            note,
            tx.kind,
            original_amount_minor,
            original_currency,
        )
        try:
            changes = await self._run(sql, params)
        except Exception as e:
            if self._is_unique_violation(e) and "idx_tx_recurring_due" in str(e):
                raise DomainValidationError(
                    "tx_date", "Recurring occurrence already exists for this date"
                ) from e
            raise
        if changes == 0:
            pocket = await self.get_pocket(pocket_id, workspace_id)
            if pocket is None:
                raise NotFound("pocket")
            card = await self._first(*stmt.select_card(pocket.card_id, workspace_id))
            if pocket.is_archived or (card is not None and bool(card["is_archived"])):
                raise DomainValidationError("pocket_id", "Pocket is archived")
            if tx.pocket_id != pocket_id:
                orig = await self.get_pocket(tx.pocket_id, workspace_id)
                if orig is not None:
                    delta = (
                        -tx.amount_minor
                        if tx.kind in (TxKind.INCOME, TxKind.ADJUSTMENT)
                        else tx.amount_minor
                    )
                    if orig.balance_minor + delta < 0:
                        raise InsufficientBalance(orig.card_name, orig.currency, orig.balance_minor)
            raise InsufficientBalance(pocket.card_name, pocket.currency, pocket.balance_minor)

    async def edit_transfer_pair(
        self,
        group_id: str,
        workspace_id: str,
        out_amount_minor: int,
        in_amount_minor: int,
        tx_date: str,
        note: str,
    ) -> None:
        sql, params = stmt.edit_transfer_pair(
            group_id, workspace_id, out_amount_minor, in_amount_minor, tx_date, note
        )
        if await self._run(sql, params) != 2:
            legs = await self.get_transfer_pair(group_id, workspace_id)
            if not legs:
                raise NotFound("transaction")
            for leg in legs:
                pocket = await self.get_pocket(leg.pocket_id, workspace_id)
                if pocket is None:
                    continue
                if leg.kind == TxKind.TRANSFER_OUT:
                    projected = pocket.balance_minor + leg.amount_minor - out_amount_minor
                else:
                    projected = pocket.balance_minor - leg.amount_minor + in_amount_minor
                if projected < 0:
                    raise InsufficientBalance(
                        pocket.card_name, pocket.currency, pocket.balance_minor
                    )
            pocket = await self.get_pocket(legs[0].pocket_id, workspace_id)
            assert pocket is not None
            raise InsufficientBalance(pocket.card_name, pocket.currency, pocket.balance_minor)

    async def delete_transaction(
        self,
        tx_id: str,
        workspace_id: str,
    ) -> None:
        tx = await self.get_transaction(tx_id, workspace_id)
        if tx is None:
            raise NotFound("transaction")
        sql, params = stmt.delete_transaction(tx_id, workspace_id)
        if await self._run(sql, params) == 0:
            pocket = await self.get_pocket(tx.pocket_id, workspace_id)
            assert pocket is not None
            raise InsufficientBalance(pocket.card_name, pocket.currency, pocket.balance_minor)

    async def delete_transfer_pair(
        self,
        group_id: str,
        workspace_id: str,
    ) -> None:
        sql, params = stmt.delete_transfer_pair(group_id, workspace_id)
        if await self._run(sql, params) != 2:
            row = await self._first(*stmt.select_transfer_in_pocket(group_id, workspace_id))
            if row is None:
                raise NotFound("transaction")
            pocket = await self.get_pocket(
                row["pocket_id"],
                workspace_id,
            )
            assert pocket is not None
            raise InsufficientBalance(pocket.card_name, pocket.currency, pocket.balance_minor)

    def _group_cards(self, rows: list[dict]) -> list[Card]:
        cards: dict[str, list[dict]] = {}
        for row in rows:
            cards.setdefault(
                row["card_id"],
                [],
            ).append(row)
        result: list[Card] = []
        for group in cards.values():
            first = group[0]
            card = Card(
                id=first["card_id"],
                workspace_id=first["workspace_id"],
                name=first["card_name"],
                institution=first["card_institution"],
                color_hex=first["color_hex"],
                include_in_total=bool(first["include_in_total"]),
                sort_order=first["sort_order"],
                is_archived=bool(first["card_is_archived"]),
                match_hints=first.get("match_hints", ""),
            )
            for row in group:
                if row["currency"] is not None:
                    card.pockets.append(_pocket_from_row(row))
            result.append(card)
        return result

    async def list_cards_with_pockets(self, workspace_id: str) -> list[Card]:
        return self._group_cards(await self._all(*stmt.select_cards_with_pockets(workspace_id)))

    async def list_archived_cards(self, workspace_id: str) -> list[Card]:
        return self._group_cards(await self._all(*stmt.select_archived_cards(workspace_id)))

    async def list_pocket_currencies(self, workspace_id: str) -> list[str]:
        rows = await self._all(*stmt.select_pocket_currencies(workspace_id))
        return [row["currency"] for row in rows]

    async def recent_transactions(
        self,
        workspace_id: str,
        limit: int,
    ) -> list[dict]:
        return await self._all(*stmt.select_recent_transactions(workspace_id, limit))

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
    ) -> list[dict]:
        sql, params = stmt.select_transactions(
            workspace_id, date_from, date_to, pocket_id, category_id, kind, search, card_id
        )
        return await self._all(sql, params)

    async def month_rows(
        self,
        workspace_id: str,
        date_from: str,
        date_to: str,
    ) -> list[dict]:
        return await self._all(*stmt.select_month_rows(workspace_id, date_from, date_to))

    async def list_categories(self, workspace_id: str) -> list[dict]:
        return await self._all(*stmt.select_categories(workspace_id))

    async def list_archived_categories(self, workspace_id: str) -> list[dict]:
        return _with_ref_count(await self._all(*stmt.select_archived_categories(workspace_id)))

    async def upsert_fx_rates(
        self,
        rows: list[tuple[(str, str, float, str)]],
    ) -> None:
        if rows:
            await self._batch(stmt.upsert_fx_rates(rows))

    async def all_fx_rates(self) -> list[dict]:
        return await self._all(*stmt.select_fx_rates())

    async def latest_fx_rates(self) -> list[dict]:
        return await self._all(*stmt.select_latest_fx_rates())

    async def latest_fx_meta(self) -> dict | None:
        return await self._first(*stmt.select_fx_meta())

    async def latest_fx_meta_for_date(self, rate_date: str) -> dict | None:
        return await self._first(*stmt.select_fx_meta_for_date(rate_date))

    async def has_fx_rates(self, rate_date: str) -> bool:
        return await self._first(*stmt.has_fx_rates(rate_date)) is not None

    async def update_user_preferences(
        self,
        user_id: str,
        display_currency: str,
        timezone: str,
    ) -> None:
        await self._run(*stmt.update_user_preferences(user_id, display_currency, timezone))

    async def create_category(
        self,
        workspace_id: str,
        name: str,
        kind: str,
    ) -> None:
        try:
            await self._run(
                *stmt.insert_category_strict(
                    self.new_id(),
                    workspace_id,
                    name,
                    kind,
                )
            )
        except Exception as e:
            if self._is_unique_violation(e):
                raise DomainValidationError("name", f"Category '{name}' already exists") from e
            raise

    async def update_category(
        self,
        category_id: str,
        workspace_id: str,
        name: str,
        kind: str,
        is_archived: bool,
    ) -> None:
        try:
            await self._run(
                *stmt.update_category(
                    category_id,
                    workspace_id,
                    name,
                    kind,
                    is_archived,
                )
            )
        except Exception as e:
            if self._is_unique_violation(e):
                raise DomainValidationError("name", f"Category '{name}' already exists") from e
            raise

    async def delete_category(
        self,
        category_id: str,
        workspace_id: str,
    ) -> None:
        changes = await self._run(*stmt.delete_category(category_id, workspace_id))
        if changes > 0:
            return
        usage = await self._first(*stmt.select_category_usage(category_id, workspace_id))
        if usage is None:
            raise NotFound("Category")
        if not usage["is_archived"]:
            raise DomainValidationError("is_archived", "Archive category before deleting")
        raise DomainValidationError(
            "category_id",
            "Category is referenced by existing transactions or recurring items",
        )

    async def create_tag(
        self,
        workspace_id: str,
        name: str,
        color_hex: str,
    ) -> None:
        try:
            await self._run(
                *stmt.insert_tag(
                    self.new_id(),
                    workspace_id,
                    name,
                    color_hex,
                )
            )
        except Exception as e:
            if self._is_unique_violation(e):
                raise DomainValidationError("name", f"Tag '{name}' already exists") from e
            raise

    async def update_tag(
        self,
        tag_id: str,
        workspace_id: str,
        name: str,
        color_hex: str,
    ) -> None:
        try:
            await self._run(
                *stmt.update_tag(
                    tag_id,
                    workspace_id,
                    name,
                    color_hex,
                )
            )
        except Exception as e:
            if self._is_unique_violation(e):
                raise DomainValidationError("name", f"Tag '{name}' already exists") from e
            raise

    async def delete_tag(
        self,
        tag_id: str,
        workspace_id: str,
    ) -> None:
        await self._run(*stmt.delete_tag(tag_id, workspace_id))

    async def list_tags(self, workspace_id: str) -> list[dict]:
        return await self._all(*stmt.select_tags(workspace_id))

    async def export_rows(self, workspace_id: str) -> list[dict]:
        return await self._all(*stmt.select_export_transactions(workspace_id))

    async def backup_tables(self, workspace_id: str) -> dict:
        return {
            "cards": await self._all(*stmt.select_backup_cards(workspace_id)),
            "pockets": await self._all(*stmt.select_backup_pockets(workspace_id)),
            "categories": await self._all(*stmt.select_backup_categories(workspace_id)),
            "recurring_tags": await self._all(*stmt.select_backup_tags(workspace_id)),
            "recurring_items": await self._all(*stmt.select_backup_recurring_items(workspace_id)),
            "recurring_item_tags": await self._all(
                *stmt.select_backup_recurring_item_tags(workspace_id)
            ),
            "transactions": await self._all(*stmt.select_backup_transactions(workspace_id)),
        }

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
    ) -> str:
        item_id = self.new_id()
        statements = [
            stmt.insert_recurring_item(
                item_id,
                workspace_id,
                pocket_id,
                category_id,
                name,
                billing_amount_minor,
                billing_currency,
                interval_unit,
                interval_count,
                next_due_date,
                auto_confirm,
                metadata_json,
                notify_days_before,
            )
        ]
        statements += [stmt.insert_item_tag(item_id, tag_id, workspace_id) for tag_id in tag_ids]
        await self._batch(statements)
        return item_id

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
    ) -> None:
        statements = [
            stmt.update_recurring_item(
                item_id,
                workspace_id,
                pocket_id,
                category_id,
                name,
                billing_amount_minor,
                billing_currency,
                interval_unit,
                interval_count,
                next_due_date,
                auto_confirm,
                is_active,
                metadata_json,
                notify_days_before,
            ),
            stmt.delete_item_tags(item_id, workspace_id),
        ]
        statements += [stmt.insert_item_tag(item_id, tag_id, workspace_id) for tag_id in tag_ids]
        await self._batch(statements)

    async def delete_recurring_item(
        self,
        item_id: str,
        workspace_id: str,
    ) -> None:
        if await self._first(*stmt.recurring_item_referenced(item_id)) is not None:
            await self._run(*stmt.deactivate_recurring_item(item_id, workspace_id))
        else:
            await self._run(*stmt.delete_recurring_item(item_id, workspace_id))

    async def toggle_recurring_auto(
        self,
        item_id: str,
        workspace_id: str,
        auto_confirm: bool,
    ) -> None:
        await self._run(*stmt.update_recurring_auto_confirm(item_id, workspace_id, auto_confirm))

    async def set_recurring_active(
        self,
        item_id: str,
        workspace_id: str,
        is_active: bool,
    ) -> None:
        changes = await self._run(*stmt.update_recurring_active(item_id, workspace_id, is_active))
        if changes == 0:
            row = await self._first(*stmt.select_recurring_id(item_id, workspace_id))
            if row is None:
                raise NotFound("recurring item")
            raise DomainValidationError("pocket_id", "Pocket or card is archived")

    async def list_referenced_recurring_ids(self, workspace_id: str) -> set[str]:
        rows = await self._all(*stmt.select_referenced_recurring_ids(workspace_id))
        return {row["recurring_id"] for row in rows}

    async def list_recurring_items(
        self,
        workspace_id: str,
        tag_id: str | None = None,
        include_tags: bool = True,
    ) -> list[RecurringItem]:
        rows = await self._all(*stmt.select_recurring_items(workspace_id, tag_id))
        tag_rows = await self._all(*stmt.select_item_tags(workspace_id)) if include_tags else []
        return _build_recurring_items(rows, tag_rows)

    async def load_dashboard_snapshot(
        self,
        workspace_id: str,
        date_from: str,
        date_to: str,
        recent_limit: int = 10,
    ) -> dict:
        rows = await self._batch_read(
            [
                stmt.select_cards_with_pockets(workspace_id),
                stmt.select_archived_cards(workspace_id),
                stmt.select_recent_transactions(workspace_id, recent_limit),
                stmt.select_fx_rates(),
                stmt.select_month_rows(workspace_id, date_from, date_to),
                stmt.select_recurring_items(workspace_id),
                stmt.select_pending_transactions(workspace_id),
                stmt.select_fx_meta(),
                stmt.select_categories(workspace_id),
            ]
        )
        return {
            "cards": self._group_cards(rows[0]),
            "archived_cards": self._group_cards(rows[1]),
            "recent": rows[2],
            "fx_rates": rows[3],
            "month_rows": rows[4],
            "recurring_items": _build_recurring_items(rows[5], []),
            "pending": rows[6],
            "fx_meta": rows[7][0] if rows[7] else None,
            "categories": rows[8],
        }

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
    ) -> dict:
        rows = await self._batch_read(
            [
                stmt.select_transactions(
                    workspace_id, date_from, date_to, pocket_id, category_id, kind, search, card_id
                ),
                stmt.select_fx_rates(),
                stmt.select_month_rows(workspace_id, date_from, date_to),
                stmt.select_cards_with_pockets(workspace_id),
                stmt.select_categories(workspace_id),
                stmt.select_fx_meta(),
            ]
        )
        return {
            "rows": rows[0],
            "fx_rates": rows[1],
            "month_rows": rows[2],
            "cards": self._group_cards(rows[3]),
            "categories": rows[4],
            "fx_meta": rows[5][0] if rows[5] else None,
        }

    async def load_recurring_snapshot(
        self,
        workspace_id: str,
        tag_id: str | None = None,
    ) -> dict:
        statements = [
            stmt.select_recurring_items(workspace_id, tag_id),
            stmt.select_item_tags(workspace_id),
            stmt.select_referenced_recurring_ids(workspace_id),
            stmt.select_fx_rates(),
            stmt.select_tags(workspace_id),
            stmt.select_pocket_currencies(workspace_id),
            stmt.select_fx_meta(),
        ]
        if tag_id:
            statements.append(stmt.select_recurring_items(workspace_id))
        rows = await self._batch_read(statements)
        items = _build_recurring_items(rows[0], rows[1])
        all_items = _build_recurring_items(rows[7], []) if tag_id else items
        return {
            "items": items,
            "all_items": all_items,
            "referenced_ids": {row["recurring_id"] for row in rows[2]},
            "fx_rates": rows[3],
            "tags": rows[4],
            "pocket_currencies": [row["currency"] for row in rows[5]],
            "fx_meta": rows[6][0] if rows[6] else None,
        }

    async def load_settings_snapshot(self, workspace_id: str) -> dict:
        rows = await self._batch_read(
            [
                stmt.select_categories(workspace_id),
                stmt.select_archived_categories(workspace_id),
                stmt.select_tags(workspace_id),
                stmt.select_latest_fx_rates(),
                stmt.select_fx_meta(),
                stmt.select_pocket_currencies(workspace_id),
                stmt.select_recent_processed_emails(workspace_id, 15),
                stmt.count_push_subscriptions(workspace_id),
            ]
        )
        return {
            "categories": rows[0],
            "archived_categories": _with_ref_count(rows[1]),
            "tags": rows[2],
            "latest_fx_rates": rows[3],
            "fx_meta": rows[4][0] if rows[4] else None,
            "pocket_currencies": [row["currency"] for row in rows[5]],
            "recent_emails": rows[6],
            "push_device_count": int(rows[7][0]["count"]) if rows[7] else 0,
        }

    async def load_quick_add_snapshot(self, workspace_id: str) -> dict:
        rows = await self._batch_read(
            [
                stmt.select_cards_with_pockets(workspace_id),
                stmt.select_categories(workspace_id),
            ]
        )
        return {
            "cards": self._group_cards(rows[0]),
            "categories": rows[1],
        }

    async def due_recurring_items(
        self,
        workspace_id: str,
        workspace_today: str,
    ) -> list[dict]:
        return await self._all(*stmt.select_due_recurring_items(workspace_id, workspace_today))

    async def workspaces_with_timezones(self) -> list[dict]:
        return await self._all(*stmt.select_workspaces_with_timezones())

    async def run_batch(self, statements: list[tuple[str, list]]) -> list[int]:
        return await self._batch(statements)

    async def update_recurring_due(
        self,
        item_id: str,
        workspace_id: str,
        new_due: str,
    ) -> None:
        await self._run(*stmt.update_recurring_due(item_id, workspace_id, new_due))

    async def pending_transactions(self, workspace_id: str) -> list[dict]:
        return await self._all(*stmt.select_pending_transactions(workspace_id))

    async def confirm_pending(
        self,
        tx_id: str,
        workspace_id: str,
        amount_minor: int,
        pocket_id: str,
        tx_date: str,
        category_id: str | None,
        note: str,
        kind: str = TxKind.EXPENSE,
    ) -> bool:
        try:
            changes = await self._run(
                *stmt.confirm_pending_transaction(
                    tx_id,
                    workspace_id,
                    amount_minor,
                    pocket_id,
                    tx_date,
                    category_id,
                    note,
                    kind,
                )
            )
        except Exception as e:
            if self._is_unique_violation(e) and "idx_tx_recurring_due" in str(e):
                raise DomainValidationError(
                    "tx_date", "Recurring occurrence already exists for this date"
                ) from e
            raise
        return changes > 0

    async def skip_pending(
        self,
        tx_id: str,
        workspace_id: str,
    ) -> None:
        await self._run(*stmt.skip_pending_transaction(tx_id, workspace_id))

    async def cancel_recurring_pending(
        self,
        tx_id: str,
        workspace_id: str,
    ) -> None:
        await self._batch(stmt.cancel_recurring_pending(tx_id, workspace_id))

    async def upcoming_recurring_for_notification(
        self,
        workspace_id: str,
        workspace_today: str,
    ) -> list[dict]:
        return await self._all(
            *stmt.select_upcoming_recurring_for_notification(workspace_id, workspace_today)
        )

    async def mark_recurring_notified(
        self,
        item_id: str,
        workspace_id: str,
        due_date: str,
    ) -> None:
        await self._run(*stmt.update_recurring_last_notified(item_id, workspace_id, due_date))

    async def get_processed_email(
        self,
        workspace_id: str,
        message_id: str,
    ) -> dict | None:
        return await self._first(*stmt.select_processed_email(workspace_id, message_id))

    async def record_processed_email(
        self,
        workspace_id: str,
        message_id: str,
        sender: str,
        subject: str,
        status: str,
        reason: str,
        extracted_json: str = "{}",
    ) -> bool:
        return (
            await self._run(
                *stmt.upsert_processed_email_only(
                    workspace_id,
                    message_id,
                    sender,
                    subject,
                    status,
                    reason,
                    extracted_json,
                )
            )
            > 0
        )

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
    ) -> bool:
        tx_id = self.new_id()
        counts = await self._batch(
            [
                stmt.insert_email_pending_transaction(
                    tx_id,
                    workspace_id,
                    user_id,
                    pocket_id,
                    category_id,
                    kind,
                    amount_minor,
                    original_amount_minor,
                    original_currency,
                    tx_date,
                    note,
                    message_id,
                ),
                stmt.upsert_processed_email_for_tx(
                    workspace_id,
                    message_id,
                    sender,
                    subject,
                    reason,
                    tx_id,
                    extracted_json,
                ),
            ]
        )
        return counts == [1, 1]

    async def list_recent_processed_emails(
        self,
        workspace_id: str,
        limit: int = 15,
    ) -> list[dict]:
        return await self._all(*stmt.select_recent_processed_emails(workspace_id, limit))

    async def list_duplicate_candidates(
        self,
        workspace_id: str,
        date_from: str,
        date_to: str,
    ) -> list[dict]:
        return await self._all(*stmt.select_duplicate_candidates(workspace_id, date_from, date_to))

    async def upsert_push_subscription(
        self,
        workspace_id: str,
        user_id: str,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_agent: str,
        max_subscriptions: int | None = None,
    ) -> bool:
        changes = await self._run(
            *stmt.upsert_push_subscription(
                self.new_id(),
                workspace_id,
                user_id,
                endpoint,
                p256dh,
                auth,
                user_agent,
                max_subscriptions=max_subscriptions,
            )
        )
        return changes > 0

    async def delete_push_subscription_by_endpoint(
        self,
        workspace_id: str,
        user_id: str,
        endpoint: str,
    ) -> None:
        await self._run(*stmt.delete_push_subscription_by_endpoint(workspace_id, user_id, endpoint))

    async def delete_push_subscription_by_id(
        self,
        sub_id: str,
        workspace_id: str,
    ) -> None:
        await self._run(*stmt.delete_push_subscription_by_id(sub_id, workspace_id))

    async def list_push_subscriptions(self, workspace_id: str) -> list[dict]:
        return await self._all(*stmt.select_push_subscriptions(workspace_id))

    async def count_push_subscriptions(self, workspace_id: str) -> int:
        row = await self._first(*stmt.count_push_subscriptions(workspace_id))
        return int(row["count"]) if row is not None else 0

    async def touch_push_subscription_last_used(
        self,
        sub_id: str,
        workspace_id: str,
    ) -> None:
        await self._run(*stmt.touch_push_subscription_last_used(sub_id, workspace_id))

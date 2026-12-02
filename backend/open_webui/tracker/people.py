"""Map the owner names the LLM read from messages ("Long", "anh Long") to user accounts.

Only a single unambiguous match is linked: two people who could both be "Long" leave the owner unlinked
rather than guessed, so "my work" never shows someone else's task.
"""

import re
from dataclasses import dataclass
from typing import Optional

from open_webui.models.channels import Channels
from open_webui.models.users import Users
from open_webui.tracker.schema import ProjectState, normalize_key

# Forms of address that precede a name in Vietnamese chats ("anh Long", "chị Lan", "sếp Hùng").
_HONORIFICS = {
    'anh', 'chi', 'em', 'a', 'c', 'e', 'ban', 'bac', 'co', 'chu', 'thay', 'sep', 'ong', 'ba', 'dong', 'mr', 'ms',
    'mrs', 'miss', 'sir',
}  # fmt: skip


@dataclass
class Person:
    id: str
    name: str
    email: str = ''
    role: str = ''  # system role: admin | user | pending


def _name_key(name: str) -> list[str]:
    # A role or team in brackets is not part of the name: "Long (BE)" is Long.
    tokens = normalize_key(re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', name or '')).split()
    while len(tokens) > 1 and tokens[0] in _HONORIFICS:
        tokens = tokens[1:]
    return tokens


def same_words(tokens: list[str], person: Person) -> bool:
    """Every word of a name of two words or more is in the person's full name, in any order: "Tiến Vũ" is
    "Vũ Việt Tiến" (given name first, as people often write it)."""
    return len(tokens) >= 2 and set(tokens) <= set(_name_key(person.name))


def exact_person(name: str, people: list[Person]) -> Optional[Person]:
    """The one person whose full name (without department) is this name, or None."""
    key = ' '.join(_name_key(name))
    found = [p for p in people if key and ' '.join(_name_key(p.name)) == key]
    return found[0] if len(found) == 1 else None


def match_person(name: str, people: list[Person]) -> Optional[str]:
    """User id for an owner name, or None when nobody or more than one person matches."""
    tokens = _name_key(name)
    if not tokens:
        return None
    key = ' '.join(tokens)

    exact = [p for p in people if ' '.join(_name_key(p.name)) == key]
    if exact:
        return exact[0].id if len(exact) == 1 else None

    # "Long" or "Văn Long" against "Nguyễn Văn Long": the given name(s) end the full name.
    suffix = [p for p in people if _name_key(p.name)[-len(tokens) :] == tokens]
    if len(suffix) == 1:
        return suffix[0].id
    if len(suffix) > 1:
        return None

    compact = key.replace(' ', '')
    by_email = [p for p in people if p.email and normalize_key(p.email.split('@')[0]).replace(' ', '') == compact]
    if by_email:
        return by_email[0].id if len(by_email) == 1 else None
    reordered = [p for p in people if same_words(tokens, p)]
    return reordered[0].id if len(reordered) == 1 else None


async def channel_member_ids(channel) -> set[str]:
    """The accounts in a channel: its member list, the people and groups it is shared with, and its owner. Empty for
    a channel open to everyone that keeps no member list."""
    ids = {channel.user_id} if channel.user_id else set()
    try:
        ids.update(m.user_id for m in await Channels.get_members_by_channel_id(channel.id) if m.user_id)
    except Exception:
        pass  # channel types without a member list
    try:
        from open_webui.models.access_grants import has_public_read_access_grant
        from open_webui.models.groups import Groups

        grants = getattr(channel, 'access_grants', None) or []
        if grants and not has_public_read_access_grant(grants):
            group_ids = []
            for grant in grants:
                if grant.permission != 'read':
                    continue
                if grant.principal_type == 'user' and grant.principal_id != '*':
                    ids.add(grant.principal_id)
                elif grant.principal_type == 'group':
                    group_ids.append(grant.principal_id)
            if group_ids:
                for user_ids in (await Groups.get_group_user_ids_by_ids(group_ids, include_inherited=True)).values():
                    ids.update(user_ids)
    except Exception:
        pass
    return ids


async def channel_people(channel) -> list[Person]:
    """People who can own work in a channel: its members only (never someone else in the company). A channel open to
    everyone without a member list falls back to the people who posted in it."""
    from open_webui.tracker.models import Trackers

    ids = await channel_member_ids(channel)
    if len(ids - {channel.user_id}) == 0:
        ids |= set(await Trackers.get_author_ids(channel.id))
    if not ids:
        return []
    return [
        Person(id=u.id, name=u.name or '', email=u.email or '', role=u.role or '')
        for u in await Users.get_users_by_user_ids(list(ids))
    ]


async def channel_roles(channel) -> tuple[list[str], set[str]]:
    """(active member ids, manager ids) of a channel; empty for channel types without a member list."""
    try:
        members = await Channels.get_members_by_channel_id(channel.id)
    except Exception:
        return [], set()
    active = [m for m in members if m.user_id and getattr(m, 'is_active', True)]
    return [m.user_id for m in active], {m.user_id for m in active if getattr(m, 'role', None) == 'manager'}


def link_owners(state: ProjectState, people: list[Person], aliases: Optional[dict] = None) -> bool:
    """Fill phu_trach_ids from phu_trach for every open item; a channel alias ("Duy" -> an account) wins. An owner
    marked outside the company or as a team whose name is exactly the full name of a channel member is that member
    (a file reading may mark a colleague as outside). Returns True when anything changed."""
    if state.evidence_pipeline_version:
        # Semantic plans already carry explicit account IDs. A member joining must not trigger a new name guess.
        return False
    aliases = aliases or {}
    changed = False
    for item in state.hang_muc:
        for name in [*item.ben_ngoai, *item.doi_nhom]:
            if name in item.phu_trach and exact_person(name, people):
                item.ben_ngoai = [n for n in item.ben_ngoai if n != name]
                item.doi_nhom = [n for n in item.doi_nhom if n != name]
                changed = True
        ids = []
        for name in item.phu_trach:
            if name in item.ben_ngoai or name in item.doi_nhom:
                continue
            user_id = item.phu_trach_links.get(name) or aliases.get(normalize_key(name)) or match_person(name, people)
            if user_id and user_id not in ids:
                ids.append(user_id)
        if ids != item.phu_trach_ids:
            item.phu_trach_ids = ids
            changed = True
    return changed


async def relink_channel(channel_id: str) -> bool:
    """Link the owners of a channel's items again with its current members: run when people join a channel, so the
    work already written to their name ("Vương Bá Tuấn") reaches their account. Returns True when anything changed."""
    from open_webui.tracker import channel_config
    from open_webui.tracker.models import Trackers

    channel = await Channels.get_channel_by_id(channel_id)
    if not channel or not await Trackers.get_state(channel_id):
        return False
    people = await channel_people(channel)
    aliases = (await channel_config.get(channel_id)).get('bi_danh')
    return await Trackers.edit_state(channel_id, lambda state: link_owners(state, people, aliases))

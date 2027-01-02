"""Idempotent command-tree interaction checks shared by cogs.

Each cog registers a named check with a priority. A single dispatcher replaces
``tree.interaction_check`` while preserving any pre-existing callback, so cog
load order and extension reloads cannot silently drop another guard.
"""

import asyncio
import inspect
import logging

logger = logging.getLogger("i_GENTIC")

_HOOKS_ATTR = "_gentic_interaction_hooks"
_SEQ_ATTR = "_gentic_interaction_hook_seq"
_DISPATCHER_ATTR = "_gentic_interaction_dispatcher"
_BASE_CHECK_ATTR = "_gentic_interaction_base_check"


def _call_check(check, interaction):
    result = check(interaction)
    if inspect.isawaitable(result):
        return result
    async def _wrap():
        return result
    return _wrap()


def register_interaction_check(bot, key, check, *, priority=100):
    tree = getattr(bot, "tree", None)
    if tree is None:
        return False

    hooks = getattr(tree, _HOOKS_ATTR, None)
    if hooks is None:
        hooks = {}
        setattr(tree, _HOOKS_ATTR, hooks)
        setattr(tree, _SEQ_ATTR, 0)

    dispatcher = getattr(tree, _DISPATCHER_ATTR, None)
    if dispatcher is None:
        current = getattr(tree, "interaction_check", None)
        setattr(tree, _BASE_CHECK_ATTR, current)

        async def dispatcher(interaction):
            base_check = getattr(tree, _BASE_CHECK_ATTR, None)
            if base_check is not None and base_check is not dispatcher:
                try:
                    allowed = await _call_check(base_check, interaction)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Interaction base check failed")
                else:
                    if not allowed:
                        return False

            ordered = sorted(
                getattr(tree, _HOOKS_ATTR, {}).items(),
                key=lambda item: (item[1][0], item[1][1]),
            )
            for hook_key, (_, _, hook) in ordered:
                try:
                    allowed = await _call_check(hook, interaction)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        f"Interaction check '{hook_key}' failed"
                    )
                    continue
                if not allowed:
                    return False
            return True

        setattr(tree, _DISPATCHER_ATTR, dispatcher)
        tree.interaction_check = dispatcher

    seq = int(getattr(tree, _SEQ_ATTR, 0)) + 1
    setattr(tree, _SEQ_ATTR, seq)
    hooks[key] = (int(priority), seq, check)
    return True


def unregister_interaction_check(bot, key, check=None):
    tree = getattr(bot, "tree", None)
    if tree is None:
        return False
    hooks = getattr(tree, _HOOKS_ATTR, None)
    if not hooks or key not in hooks:
        return False
    if check is not None:
        registered = hooks[key][2]
        same = registered is check
        if not same:
            registered_self = getattr(registered, "__self__", None)
            check_self = getattr(check, "__self__", None)
            same = (
                registered_self is not None
                and check_self is not None
                and registered_self is check_self
                and getattr(registered, "__func__", None)
                is getattr(check, "__func__", None)
            )
        if not same:
            return False
    hooks.pop(key, None)
    return True

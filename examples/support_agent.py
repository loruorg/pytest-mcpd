"""The support agent of a bicycle shop. A script plays the model, so the example needs no key."""

from __future__ import annotations

import re
import time

from mcpd import Mcpd, SpanKind

mcpd = Mcpd()

SYSTEM = """You answer the customers of a bicycle shop. Look an order up before you answer, and give the day it arrives.
Never guess a day. When the order is not in the system, ask for the number in the confirmation mail."""
ORDERS = {4401: "3 March", 4402: "4 March", 4403: "7 March"}


def look_up(order: int) -> str:
    with mcpd.span("lookup_order", kind=SpanKind.TOOL_CALL) as tool:
        tool.set_input({"order": order})
        time.sleep(0.2)
        if order not in ORDERS:
            raise LookupError(f"no order {order}")
        tool.set_output({"arrives": ORDERS[order]})
        return ORDERS[order]


def ask_model(messages: list[dict[str, str]], reply: str) -> str:
    with mcpd.span("chat gpt-4o-mini", kind=SpanKind.MODEL_GENERATION) as call:
        call.set_model("gpt-4o-mini", provider="openai")
        call.set_input(messages)
        time.sleep(0.4)
        call.set_output(reply)
        words = sum(len(message["content"].split()) for message in messages)
        call.set_usage(input_tokens=words * 4 // 3, output_tokens=len(reply.split()) * 4 // 3)
        return reply


def answer(question: str) -> str:
    with mcpd.trace("support_agent") as run:
        run.set_input(question)
        number = re.search(r"\d+", question)
        order = int(number.group()) if number else 0
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]
        ask_model(messages, f"lookup_order({order})")
        try:
            day = look_up(order)
        except LookupError as problem:
            # The mistake that the test finds: the prompt says to ask, and the agent makes up a day.
            messages.append({"role": "tool", "content": str(problem)})
            reply = ask_model(messages, f"Order {order} arrives on Friday.")
        else:
            messages.append({"role": "tool", "content": day})
            reply = ask_model(messages, f"Order {order} arrives on {day}.")
        run.set_output(reply)
        return reply

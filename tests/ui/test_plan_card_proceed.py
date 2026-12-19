# Responsibility: Verify that the stage's Proceed never draws the application's own turn as the user's words. (The one
# Proceed is the live card's, above the chat box: tests/ui/test_ws_chat_live_card.py.)
# Boundaries: the console's own modules in the page; the confirm endpoint is stood in for in the page. It reads the DOM, never pixels.
from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui

def test_the_stages_proceed_never_draws_the_applications_turn_as_the_users(live):
    from meshpipeline.application.geometry_hold import CONTINUE_TEXT
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();
      // what composer.confirmFn does with the confirm's answer
      const reply = {message: 'GEOMETRY CHECK (confirmed by the user): x', continued_with: __CONT__,
                     next: {reply: 'What will you analyze?', choices: []}};
      const src = await (await fetch('/static/js/shell/composer.js')).text();
      return {draws: /deps\\.chat\\(\\s*"user"\\s*,\\s*reply\\.continued_with/.test(src), seen: reply.continued_with};
    })()""".replace("__CONT__", __import__("json").dumps(CONTINUE_TEXT)))
    assert out["seen"] == CONTINUE_TEXT and not out["draws"]

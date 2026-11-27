"""Track B command builders; run only inside the identical authoring image.
External supervisor supplies deadline, token/cost reservation and transcript capture.
CLI flags must be smoke-qualified against frozen installed versions before P1.
"""
from .scaffold import PROMPT

def launcher(vendor: str, model: str) -> list[str]:
    if vendor=='anthropic':
        return ['claude','--print','--output-format','stream-json','--verbose','--model',model,PROMPT]
    if vendor=='openai':
        return ['codex','exec','--json','--model',model,'-c','model_reasoning_effort="high"',PROMPT]
    if vendor=='google':
        return ['gemini','--model',model,'--output-format','stream-json','--prompt',PROMPT]
    raise ValueError('vendor CLI not qualified')

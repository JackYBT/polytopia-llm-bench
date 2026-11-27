import tempfile
import unittest
from pathlib import Path
from bench.claude_code import ClaudeCodeModel


class ClaudeNames(unittest.TestCase):
    def test_bare_and_qualified_names_preserve_identical_arguments_for_all_models(self):
        for ident in ['claude-opus-5-5', 'claude-fable-5-2', 'claude-sonnet-5-2', 'claude-haiku-5-2']:
            with tempfile.TemporaryDirectory() as folder:
                model = ClaudeCodeModel(ident, scratch=Path(folder))
                model._spec_names = {'submit_turn', 'inspect'}
                results = []
                for name in ['submit_turn', 'mcp__bench__submit_turn']:
                    start = {'model': ident, 'id': 'id', 'usage': {'input_tokens': 2}}
                    reply = model._reply(start, [{'block': {'type': 'tool_use', 'name': name,
                        'id': 'call', 'input': {}}, 'json': '{"actions":[{"EndTurn":{}}]}'}], 'tool_use', 3)
                    results.append(reply)
                self.assertEqual(results[0], results[1])
                self.assertEqual(results[0]['choices'][0]['message']['tool_calls'][0]['function'],
                    {'name': 'submit_turn', 'arguments': '{"actions":[{"EndTurn":{}}]}'})
                model.close()



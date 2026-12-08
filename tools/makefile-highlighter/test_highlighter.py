import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location('highlighter', pathlib.Path(__file__).with_name('server.py'))
highlighter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(highlighter)


class HighlightTests(unittest.TestCase):
    def roles(self, text):
        return [(text[a:b], kind, flags) for a, b, kind, flags in highlighter.highlight(text)]

    def test_make_and_embedded_shell(self):
        text = 'ENV ?= dev\n.PHONY: build\nbuild: main.go\n\t@export ENV="$(ENV)"; \\\n\t if [ "$$ENV" = dev ]; then echo "hello $$ENV"; fi\n\tgo build -o "bin/game" ./apps/game\n'
        roles = self.roles(text)
        self.assertIn(('build', 'function', 1), roles)
        self.assertIn(('ENV', 'variable', 0), roles)
        self.assertIn(('go', 'namespace', 0), roles)
        self.assertIn(('echo', 'namespace', 0), roles)
        self.assertIn(('if', 'selfKeyword', 0), roles)
        self.assertIn(('"bin/game"', 'parameter', 0), roles)
        self.assertIn(('$$ENV', 'variable', 0), roles)

    def test_comments_do_not_become_commands(self):
        roles = self.roles('# echo "no"\nall:\n\t# rm -rf "no"\n')
        self.assertFalse(any(k == 'namespace' for _, k, _ in roles))

    def test_make_functions_and_variables(self):
        roles = self.roles('FILES := $(wildcard apps/*.go)\nall:\n\t@cp "$<" "$@"\n')
        self.assertIn(('wildcard', 'namespace', 0), roles)
        self.assertIn(('$<', 'variable', 0), roles)
        self.assertIn(('$@', 'variable', 0), roles)

    def test_encoded_positions_are_utf16_and_nonoverlapping(self):
        text = 'all:\n\t@echo "😀你好"; echo "ok"\n'
        data = highlighter.encode(text)
        line = col = 0
        decoded = []
        ends = {}
        for dl, dc, size, kind, flags in zip(*[iter(data)] * 5):
            line += dl
            col = dc if dl else col + dc
            self.assertGreater(size, 0)
            self.assertGreaterEqual(col, ends.get(line, 0))
            ends[line] = col + size
            decoded.append((line, col, kind))
        expected = len('\t@echo "😀你好"; '.encode('utf-16-le')) // 2
        self.assertIn((1, expected, highlighter.LEGEND.index('function')), decoded)


if __name__ == '__main__':
    unittest.main()

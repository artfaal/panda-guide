"""Build-time only: convert accepted HTML via pandoc; verify visible text and links."""
import argparse
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess

IDS = ('congee', 'oatmeal', 'sushi', 'rice-pudding', 'brownie', 'druzhba',
       'millet-porridge', 'buckwheat', 'pea-puree')


def sections(source):
    for recipe_id in IDS:
        match = re.search(r'<section\b[^>]*\bid="' + recipe_id + r'"[^>]*>(.*?)</section>', source, re.S)
        if not match:
            raise ValueError(f'Missing recipe: {recipe_id}')
        section = match[1]
        title = re.search(r'<h3\b[^>]*>(.*?)</h3>', section, re.S).group(1)
        wrapped = re.search(r'<div\b[^>]*class="recipe-body"[^>]*>(.*?)</div>', section, re.S)
        body = wrapped[1] if wrapped else re.sub(r'^.*?</a>', '', section, count=1, flags=re.S)
        yield recipe_id, html.unescape(re.sub('<[^>]*>', '', title)), body


class Visible(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.words, self.links = [], []
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.links.append(dict(attrs).get('href'))

    def handle_data(self, data):
        self.words.append(data)

    def normalized(self):
        return re.sub(r'\s+', '', ''.join(self.words))


def main():
    from server import render_markdown
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path('site/index.html'))
    parser.add_argument('--output', type=Path, default=Path('backend/seed.json'))
    args = parser.parse_args()
    recipes = []
    for recipe_id, title, body in sections(args.source.read_text()):
        markdown = subprocess.run(['pandoc', '--from=html', '--to=commonmark', '--wrap=none'],
                                  input=body, text=True, capture_output=True, check=True).stdout.strip()
        original, rendered = Visible(body), Visible(render_markdown(markdown))
        if original.normalized() != rendered.normalized() or original.links != rendered.links:
            raise ValueError(f'Text/link conversion mismatch: {recipe_id}')
        print(f'{recipe_id}: text MATCH ({len(original.normalized())} characters), links MATCH ({len(original.links)})')
        recipes.append(dict(id=recipe_id, title=title, body_markdown=markdown))
    args.output.write_text(json.dumps(recipes, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    main()

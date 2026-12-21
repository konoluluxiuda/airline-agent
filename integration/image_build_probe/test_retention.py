"""Real local tag checks; never builds/pulls/runs an image or edits its pointer."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'src')]
from build_runtime_image import BASE, retain_previous


def image_id(reference):
    return subprocess.check_output(['docker', 'image', 'inspect', reference, '--format', '{{.Id}}'], text=True).strip()


class ImageRetention(unittest.TestCase):
    def test_retained_reference_survives_replacement_of_a_separate_mutable_tag(self):
        current = json.loads((ROOT / 'runtime/container-image.json').read_text())
        retained = retain_previous(current)
        self.assertEqual(image_id(retained['tag']), current['image'])
        probe = 'support-workbench-runtime:retention-probe-' + uuid4().hex[:12]
        try:
            subprocess.run(['docker', 'image', 'tag', current['image'], probe], check=True)
            subprocess.run(['docker', 'image', 'tag', BASE, probe], check=True)
            self.assertEqual(image_id(probe), image_id(BASE))
            self.assertEqual(image_id(retained['tag']), current['image'])
            self.assertEqual(image_id('support-workbench-runtime:local-fixture'), current['image'])
        finally:
            subprocess.run(['docker', 'image', 'rm', probe], check=True, stdout=subprocess.DEVNULL)

    def test_invalid_identity_cannot_retag_an_unrelated_image(self):
        current = json.loads((ROOT / 'runtime/container-image.json').read_text())
        for key, value in [('root', '/unrelated'), ('image', 'support-workbench-runtime:local-fixture')]:
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, 'previous_runtime_identity_invalid'):
                    retain_previous({**current, key: value})

    def test_missing_previous_image_stops_before_overwriting_build_tag(self):
        current = json.loads((ROOT / 'runtime/container-image.json').read_text())
        with self.assertRaisesRegex(ValueError, 'previous_runtime_image_missing_do_not_overwrite_build_tag'):
            retain_previous({**current, 'image': 'sha256:' + '0' * 64})
        self.assertEqual(image_id('support-workbench-runtime:local-fixture'), current['image'])


if __name__ == '__main__':
    unittest.main()

import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from humantyper.app import Api


class FeedbackTests(unittest.TestCase):
    def test_opens_telegram_directly_for_the_support_recipient(self):
        appdata = Path(r"C:\Users\Tester\AppData\Roaming")
        telegram = appdata / "Telegram Desktop" / "Telegram.exe"
        with patch.dict("humantyper.app.os.environ", APPDATA=str(appdata)), \
                patch.object(Path, "is_file", autospec=True, side_effect=lambda path: path == telegram), \
                patch("humantyper.app.subprocess.Popen") as launch, \
                patch("humantyper.app.os.startfile") as open_link:
            self.assertEqual(Api(None).open_feedback(), {"ok": True})
        command, = launch.call_args.args
        self.assertEqual(command[:2], [str(telegram), "--"])
        self.assertEqual(launch.call_args.kwargs["cwd"], telegram.parent)
        open_link.assert_not_called()
        link = urlsplit(command[2])
        self.assertEqual((link.scheme, link.netloc), ("tg", "resolve"))
        self.assertEqual(parse_qs(link.query), {"domain": ["Akira_Saito"]})

    def test_missing_desktop_handler_explains_how_to_find_support(self):
        with patch.object(Path, "is_file", return_value=False), \
                patch("humantyper.app.os.startfile", side_effect=OSError()) as open_link:
            result = Api(None).open_feedback()
        self.assertFalse(result["ok"])
        self.assertIn("@Akira_Saito", result["message"])
        self.assertEqual(open_link.call_args_list[0].args, ("tg://resolve?domain=Akira_Saito",))
        self.assertEqual(open_link.call_count, 1)

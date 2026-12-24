from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from tile_view_plugin.preferences import TilePreferencesView


class TilePreferencesTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = TilePreferencesView.as_view()
        self.user = get_user_model().objects.create_user(username="tile-preferences")
        self.url = "/plugin/tileview/preferences/"
        self.selection = {
            "filters": {"active": False, "assembly": True, "opened_filament": True},
            "categoryFilters": [10, 20],
            "fields": [],
            "groupVariants": True,
            "groupByCategory": False,
            "paramTemplates": [30],
        }

    def request(self, user, data=None):
        request = self.factory.get(self.url) if data is None else self.factory.put(self.url, data, format="json")
        if user is not None:
            force_authenticate(request, user=user)
        return self.view(request)

    def test_preferences_are_private_and_do_not_replace_profile_metadata(self):
        other = get_user_model().objects.create_user(username="other-tile-preferences")
        self.user.profile.set_metadata("another-plugin", {"other": 1})
        self.assertEqual(self.request(self.user).data, {})
        saved = self.request(self.user, self.selection)
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(self.request(self.user).data, self.selection)
        self.assertEqual(self.request(other).data, {})
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.get_metadata("another-plugin"), {"other": 1})

        defaults = {
            "filters": {},
            "categoryFilters": [],
            "fields": ["name", "IPN", "in_stock"],
            "groupVariants": False,
            "groupByCategory": False,
            "paramTemplates": [],
        }
        self.assertEqual(self.request(self.user, defaults).status_code, 200)
        self.assertEqual(self.request(self.user).data, defaults)

    def test_bad_preferences_are_not_saved(self):
        for invalid in (
            {"filters": {"not_a_filter": True}},
            {"filters": {"active": "false"}},
            {"filters": {"opened_filament": False}},
            {"categoryFilters": [0]},
            {"fields": ["invalid"]},
            {"paramTemplates": [-1]},
        ):
            with self.subTest(invalid=invalid):
                response = self.request(self.user, {**self.selection, **invalid})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.request(self.user).data, {})

    def test_authentication_is_required(self):
        self.assertIn(self.request(None).status_code, (401, 403))
        self.assertIn(self.request(None, self.selection).status_code, (401, 403))

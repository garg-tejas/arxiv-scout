import unittest

from scripts.check_models import route_problem

LISTING = {
    "data": [
        {
            "id": "org/model",
            "providers": [
                {"provider": "alive", "status": "live"},
                {"provider": "gone", "status": "error"},
            ],
        }
    ]
}


class RouteProblemTests(unittest.TestCase):
    def test_only_a_live_provider_of_a_listed_model_passes(self):
        self.assertIsNone(route_problem("org/model:alive", LISTING))
        self.assertIsNone(route_problem("org/model", LISTING))
        self.assertIn("gone does not serve", route_problem("org/model:gone", LISTING))
        self.assertIn("not on the router", route_problem("org/other:alive", LISTING))


if __name__ == "__main__":
    unittest.main()

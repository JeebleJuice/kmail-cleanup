import os
import base64
import sys
import unittest
from email.parser import Parser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
os.environ["KMAIL_CLEANUP_CONFIG"] = str(ROOT / "config.example.json")
sys.path.insert(0, str(ROOT))

import sort_inbox  # noqa: E402


class PreferenceLearningTests(unittest.TestCase):
    def setUp(self):
        self.original_settings = sort_inbox.AI_SETTINGS
        self.original_examples = sort_inbox.TRAINING_EXAMPLES
        sort_inbox.AI_SETTINGS = {
            "enabled": True,
            "confidence_threshold": 0.8,
            "min_examples_per_class": 3,
        }
        sort_inbox.TRAINING_EXAMPLES = [
            {"sender": f"sale{i}@shops.example", "subject": "Weekly sale discount offer", "label": "clean"}
            for i in range(4)
        ] + [
            {"sender": f"person{i}@work.example", "subject": "Project meeting notes attached", "label": "keep"}
            for i in range(4)
        ] + [
            {"sender": f"billing{i}@vendors.example", "subject": "Purchase completed card transaction", "label": "receipt"}
            for i in range(4)
        ]

    def tearDown(self):
        sort_inbox.AI_SETTINGS = self.original_settings
        sort_inbox.TRAINING_EXAMPLES = self.original_examples

    def test_learns_clean_subject_patterns(self):
        prediction = sort_inbox.learned_prediction("news@another.example", "Exclusive weekly discount offer")
        self.assertIsNotNone(prediction)
        self.assertEqual(prediction[0], "clean")

    def test_learns_keep_subject_patterns(self):
        prediction = sort_inbox.learned_prediction("colleague@elsewhere.example", "Project meeting notes")
        self.assertIsNotNone(prediction)
        self.assertEqual(prediction[0], "keep")

    def test_learns_receipt_patterns(self):
        prediction = sort_inbox.learned_prediction("billing@different.example", "Completed card transaction")
        self.assertIsNotNone(prediction)
        self.assertEqual(prediction[0], "receipt")

    def test_completed_receipt_is_routed(self):
        message = Parser().parsestr("From: billing@shop.example\nSubject: Kvittering for dit køb\n\n")
        self.assertEqual(sort_inbox.classify_receipt(message), "receipt or completed purchase")

    def test_received_order_is_routed_as_receipt(self):
        message = Parser().parsestr(
            "From: Ridge EU <supporteu@ridge.com>\n"
            "Subject: Thanks Jarl! We've received your order.\n\n"
        )
        self.assertEqual(sort_inbox.classify_receipt(message), "receipt or completed purchase")

    def test_danish_compound_receipts_are_routed(self):
        for subject in (
            "Købskvittering",
            "Betalingsbekræftelse fra LampeGuru.dk (Ordre nr. 2033466)",
            "Bekræftelse af køb",
        ):
            with self.subTest(subject=subject):
                message = Parser().parsestr(f"From: shop@example.com\nSubject: {subject}\n\n")
                self.assertEqual(
                    sort_inbox.classify_receipt(message),
                    "receipt or completed purchase",
                )

    def test_completed_order_lifecycle_is_routed(self):
        for subject in (
            "Order #51672 confirmed",
            "Ordren #30164 er bekræftet",
            "A shipment from order REU256206 is on the way",
            "Din ordre er nu gennemført",
            "Ditt paket är levererat (Order #8110931)",
            "Thank you for your Nintendo eShop purchase",
            "Kvitteringe for ordren #055e7a21ebe34a8fa39e8b4e16e6391a",
            "Betaling bekræftet - ador.com Ordre #40352572",
            "We received your new Displate order!",
            "Shipping update for order #WF7136241543",
            "A shipment from order #85735 is out for delivery",
            "UPS-opdatering: Pakken er afsendt",
            "Vi har leveret din pakke",
            "Tak for dit køb",
            "Tak for din ordre!",
            "Ticketmaster - your tickets are attached (order number 14392726)",
            "Track-and-trace - Ordre 2033466",
            "Du kan nu spore din bestilling #2104066819",
            "Forventet levering - Ordrenummer: 51150061",
            "Licenskode - Ordrenummer: 51150061",
            "Kontrakt og betingelser - ordrenr. 53922032",
            "Information om din ordre",
            "Link til ordre #30164",
            "UPS melding om forsendelse, sporingsnummer 1ZE9R6776829854626",
        ):
            with self.subTest(subject=subject):
                message = Parser().parsestr(f"From: shop@example.com\nSubject: {subject}\n\n")
                self.assertEqual(
                    sort_inbox.classify_receipt(message),
                    "receipt or completed purchase",
                )

    def test_purchase_marketing_and_order_support_are_not_receipts(self):
        for subject in (
            "Køb iPhone Xs i butikken på fredag",
            "Svar på din sag vedr ordre 2033466",
            "Tak for din ansøgning",
            "Ordre #6064, anmeld venligst dit seneste køb",
        ):
            with self.subTest(subject=subject):
                message = Parser().parsestr(f"From: shop@example.com\nSubject: {subject}\n\n")
                self.assertIsNone(sort_inbox.classify_receipt(message))

    def test_payment_problem_is_not_routed_as_receipt(self):
        message = Parser().parsestr("From: billing@shop.example\nSubject: Payment failed - action required\n\n")
        self.assertIsNone(sort_inbox.classify_receipt(message))

    def test_learned_model_cannot_invent_receipts(self):
        message = Parser().parsestr(
            "From: no-reply@twitch.tv\n"
            "Subject: A streamer just went live with a holiday giveaway\n\n"
        )
        self.assertIsNone(sort_inbox.classify_receipt(message))

    def test_product_support_thread_is_routed_to_support(self):
        message = Parser().parsestr(
            "From: Ridge Support <support@eu.ridge.com>\nSubject: Re: Powerbank not charging\n\n"
        )
        self.assertEqual(sort_inbox.classify_support(message), "product support conversation")

    def test_job_title_containing_product_support_is_not_routed(self):
        message = Parser().parsestr(
            "From: jobs@example.com\nSubject: Product Support Specialist - application submitted\n\n"
        )
        self.assertIsNone(sort_inbox.classify_support(message))

    def test_job_application_answers_are_routed_to_career(self):
        for sender, subject in (
            ("system@successfactors.com", "Vi har modtaget din ansøgning"),
            ("notifications@smartrecruiters.com", "Opdatering på din ansøgning til Netcompany"),
            ("talent@recruitee-mail.com", "Application status update for the position Unity Developer"),
            ("recruiter@example.com", "Afslag på din ansøgning til udviklerstillingen"),
        ):
            with self.subTest(subject=subject):
                message = Parser().parsestr(f"From: {sender}\nSubject: {subject}\n\n")
                self.assertIsNotNone(sort_inbox.classify_career(message))

    def test_non_job_applications_are_not_routed_to_career(self):
        for sender, subject in (
            ("service@example.com", "Vi mangler dokumentation til din ansøgning til bacheloruddannelsen Softwareudvikling"),
            ("service@example.com", "Din ansøgning om avancerede kortbetalinger med PayPal er godkendt"),
            ("gsk@kvuc.dk", "Tak for din ansøgning"),
            ("temy@itu.dk", "Afslag på ansøgning til Softwareudvikling"),
        ):
            with self.subTest(subject=subject):
                message = Parser().parsestr(f"From: {sender}\nSubject: {subject}\n\n")
                self.assertIsNone(sort_inbox.classify_career(message))

    def test_support_classification_propagates_through_thread_headers(self):
        received = Parser().parsestr(
            "From: Ridge Support <support@eu.ridge.com>\n"
            "Subject: Re: Powerbank not charging\n"
            "Message-ID: <support-reply@example.com>\n"
            "In-Reply-To: <my-reply@example.com>\n\n"
        )
        sent = Parser().parsestr(
            "From: me@example.com\n"
            "To: Ridge Support <support@eu.ridge.com>\n"
            "Subject: Re: Powerbank not charging\n"
            "Message-ID: <my-reply@example.com>\n\n"
        )
        records = [
            {"akonadi_id": "1", "message": received},
            {"akonadi_id": "2", "message": sent},
        ]
        self.assertEqual(sort_inbox.support_thread_item_ids(records), {"1", "2"})

    def test_inline_akonadi_headers_are_read(self):
        payload = base64.b64encode(
            b"From: me@example.com\nSubject: Inline message\n\nBody"
        ).decode()
        message = sort_inbox.mail.load_headers(f"inline:{payload}")
        self.assertIsNotNone(message)
        self.assertEqual(message["Subject"], "Inline message")

    def test_reconcile_tracks_source_and_destination_folders(self):
        rows = [
            {"akonadi_id": "1", "imap_uid": "101", "source_id": "21", "destination": "review"},
            {"akonadi_id": "2", "imap_uid": "102", "source_id": "26", "destination": "support"},
            {"akonadi_id": "3", "imap_uid": "103", "source_id": "21", "destination": "receipts"},
        ]
        original_db = sort_inbox.db
        sort_inbox.db = lambda _sql: [
            ["1", "101", "0", "21"],
            ["2", "999", "0", str(sort_inbox.SUPPORT)],
            ["3", "999", "0", "21"],
        ]
        try:
            pending, moved, changed = sort_inbox.reconcile_report(rows)
        finally:
            sort_inbox.db = original_db
        self.assertEqual([row["akonadi_id"] for row in pending], ["1"])
        self.assertEqual([row["akonadi_id"] for row in moved], ["2"])
        self.assertEqual([row["akonadi_id"] for row in changed], ["3"])


if __name__ == "__main__":
    unittest.main()

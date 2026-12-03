from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase


class ChildAccountListTests(APITestCase):
    def setUp(self):
        user_model = get_user_model()
        self.parent = user_model.objects.create_user(
            username="main-admin",
            password="test-password-123",
            role="main_admin",
        )
        self.child = user_model.objects.create_user(
            username="child-account",
            password="test-password-123",
            role="technician",
            parent=self.parent,
        )
        self.other_parent = user_model.objects.create_user(
            username="other-admin",
            password="test-password-123",
            role="subed_club",
        )
        self.other_child = user_model.objects.create_user(
            username="other-child",
            password="test-password-123",
            role="person",
            parent=self.other_parent,
        )

    def test_lists_only_current_users_direct_children(self):
        self.client.force_authenticate(user=self.parent)

        response = self.client.get("/users/children/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [account["username"] for account in response.data],
            ["child-account"],
        )

    def test_rejects_non_admin_like_account(self):
        self.client.force_authenticate(user=self.other_parent)

        response = self.client.get("/users/children/")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_returns_profile_details_for_owned_child(self):
        self.child.first_name = "Child"
        self.child.last_name = "Account"
        self.child.email = "child@example.com"
        self.child.save()
        self.client.force_authenticate(user=self.parent)

        response = self.client.get(f"/users/children/{self.child.pk}/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["username"], "child-account")
        self.assertEqual(response.data["first_name"], "Child")
        self.assertEqual(response.data["email"], "child@example.com")

    def test_cannot_view_another_accounts_child(self):
        self.client.force_authenticate(user=self.parent)

        response = self.client.get(f"/users/children/{self.other_child.pk}/")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_main_admin_can_delete_own_child_account(self):
        self.client.force_authenticate(user=self.parent)

        response = self.client.delete(f"/users/children/{self.child.pk}/")

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(
            get_user_model().objects.filter(pk=self.child.pk).exists()
        )

    def test_non_main_admin_cannot_delete_child_account(self):
        single_admin = get_user_model().objects.create_user(
            username="single-admin",
            password="test-password-123",
            role="single_admin",
        )
        self.client.force_authenticate(user=single_admin)

        response = self.client.delete(f"/users/children/{self.child.pk}/")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_club_role_cannot_delete_child_account(self):
        self.client.force_authenticate(user=self.other_parent)

        response = self.client.delete(
            f"/users/children/{self.other_child.pk}/"
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_unauthenticated_user_cannot_delete_child_account(self):
        response = self.client.delete(f"/users/children/{self.child.pk}/")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_main_admin_cannot_delete_another_accounts_child(self):
        self.client.force_authenticate(user=self.parent)

        response = self.client.delete(
            f"/users/children/{self.other_child.pk}/"
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_main_admin_can_update_child_profile_fields(self):
        self.client.force_authenticate(user=self.parent)

        response = self.client.patch(
            f"/users/children/{self.child.pk}/",
            {
                "username": "updated-child",
                "email": "updated@example.com",
                "first_name": "Updated",
                "last_name": "Child",
                "email_contact": "contact@example.com",
                "contact": "123456789",
                "cellphone_number": "987654321",
                "address": "Rua de Teste",
                "role": "subed_club",
                "tier": "pro",
                "bio": "Conta de teste atualizada.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["role"], "subed_club")
        self.assertEqual(response.data["tier"], "pro")
        self.assertEqual(response.data["username"], "updated-child")
        self.assertEqual(response.data["first_name"], "Updated")
        self.assertEqual(response.data["contact"], 123456789)
        self.assertEqual(response.data["bio"], "Conta de teste atualizada.")
        self.child.refresh_from_db()
        self.assertEqual(self.child.role, "subed_club")
        self.assertEqual(self.child.tier, "pro")
        self.assertEqual(self.child.username, "updated-child")

    def test_rejects_role_incompatible_with_child_parent(self):
        self.client.force_authenticate(user=self.parent)

        response = self.client.patch(
            f"/users/children/{self.child.pk}/",
            {"role": "person"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.child.refresh_from_db()
        self.assertEqual(self.child.role, "technician")

    def test_rejects_reserved_privileged_username_for_child(self):
        self.client.force_authenticate(user=self.parent)

        response = self.client.patch(
            f"/users/children/{self.child.pk}/",
            {"username": "ozefreitas"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.child.refresh_from_db()
        self.assertEqual(self.child.username, "child-account")

    def test_non_main_admin_cannot_update_child_role_or_tier(self):
        self.client.force_authenticate(user=self.other_parent)

        response = self.client.patch(
            f"/users/children/{self.other_child.pk}/",
            {"role": "person", "tier": "base"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

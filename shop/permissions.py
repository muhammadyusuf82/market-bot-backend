from rest_framework import permissions

class IsSeller(permissions.BasePermission):
    """Allows access to authenticated users with the SELLER role."""
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == "SELLER"
        )

class IsApprovedSeller(IsSeller):
    """Allows access only to sellers whose store has been approved by an admin."""

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        return bool(
            hasattr(request.user, "seller_profile")
            and request.user.seller_profile.is_approved
        )


class IsCustomer(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == "CUSTOMER"
        )


class IsProductOwner(permissions.BasePermission):
    """Object-level permission: only the seller who owns a product may edit/delete it."""

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        return bool(
            request.user
            and request.user.is_authenticated
            and hasattr(request.user, "seller_profile")
            and obj.seller_id == request.user.seller_profile.id
        )

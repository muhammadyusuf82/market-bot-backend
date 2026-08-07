from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from .filters import ProductFilter
from .models import Cart, CartItem, Category, CustomerProfile, CustomUser, Order, Product, SellerProfile
from .permissions import IsCustomer, IsProductOwner, IsSeller
from .serializers import (
    CartItemSerializer,
    CartSerializer,
    CategorySerializer,
    CheckoutSerializer,
    MeSerializer,
    OrderSerializer,
    ProductSerializer,
)
from .telegram_auth import TelegramAuthError, validate_init_data


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [permissions.AllowAny]

    @action(detail=True, methods=["post"], permission_classes=[IsCustomer])
    def toggle_favorite(self, request, pk=None):
        category = self.get_object()
        profile = request.user.customer_profile
        if profile.favorite_categories.filter(pk=category.pk).exists():
            profile.favorite_categories.remove(category)
            return Response({"status": "removed", "category": category.name})
        profile.favorite_categories.add(category)
        return Response({"status": "added", "category": category.name})


class ProductViewSet(viewsets.ModelViewSet):
    serializer_class = ProductSerializer
    filterset_class = ProductFilter
    search_fields = ["product_name", "description"]
    ordering_fields = ["price", "rating", "created_at"]

    def get_queryset(self):
        qs = Product.objects.select_related("category", "seller").all()
        if self.action in ("list", "retrieve"):
            user = self.request.user
            if user.is_authenticated and getattr(user, "role", None) == "SELLER" and hasattr(user, "seller_profile"):
                own = qs.filter(seller=user.seller_profile)
                public = qs.filter(is_active=True)
                return (own | public).distinct()
            return qs.filter(is_active=True)
        return qs

    def get_permissions(self):
        if self.action == "create":
            return [IsSeller()]
        if self.action in ["update", "partial_update", "destroy"]:
            return [IsSeller(), IsProductOwner()]
        return [permissions.AllowAny()]

    def perform_create(self, serializer):
        seller_profile = self.request.user.seller_profile
        serializer.save(seller=seller_profile)


class CartViewSet(viewsets.GenericViewSet):
    """A thin wrapper around the caller's own cart - there is only ever one per user."""

    serializer_class = CartSerializer
    permission_classes = [IsCustomer]

    def get_object(self):
        cart, _ = Cart.objects.get_or_create(user=self.request.user)
        return cart

    def list(self, request):
        return Response(self.get_serializer(self.get_object()).data)

    @action(detail=False, methods=["post"], url_path="items")
    def add_item(self, request):
        cart = self.get_object()
        product = get_object_or_404(Product, pk=request.data.get("product"), is_active=True)
        quantity = int(request.data.get("quantity", 1))
        if quantity < 1:
            return Response({"quantity": "Must be >= 1"}, status=400)
        if quantity > product.stock:
            return Response(
                {"quantity": f"Only {product.stock} unit(s) of '{product.product_name}' left in stock."},
                status=400,
            )
        item, created = CartItem.objects.get_or_create(cart=cart, product=product, defaults={"quantity": quantity})
        if not created:
            new_q = item.quantity + quantity
            if new_q > product.stock:
                return Response(
                    {"quantity": f"Only {product.stock} unit(s) of '{product.product_name}' left in stock."},
                    status=400,
                )
            item.quantity = new_q
            item.save(update_fields=["quantity"])
        return Response(self.get_serializer(cart).data)

    @action(detail=False, methods=["patch", "delete"], url_path=r"items/(?P<pk>[^/.]+)")
    def modify_item(self, request, pk=None):
        cart = self.get_object()
        item = get_object_or_404(cart.items, pk=pk)
        if request.method.lower() == "delete":
            item.delete()
            return Response(self.get_serializer(cart).data)
        quantity = int(request.data.get("quantity", item.quantity))
        if quantity < 1:
            item.delete()
        else:
            if quantity > item.product.stock:
                return Response(
                    {"quantity": f"Only {item.product.stock} unit(s) of '{item.product.product_name}' left in stock."},
                    status=400,
                )
            item.quantity = quantity
            item.save(update_fields=["quantity"])
        return Response(self.get_serializer(cart).data)

    @action(detail=False, methods=["delete"], url_path="clear")
    def clear(self, request):
        cart = self.get_object()
        cart.items.all().delete()
        return Response(self.get_serializer(cart).data)


class OrderViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = OrderSerializer
    permission_classes = [IsCustomer]

    def get_queryset(self):
        return Order.objects.filter(customer=self.request.user).prefetch_related("items")

    @action(detail=False, methods=["post"], url_path="checkout")
    def checkout(self, request):
        cart, _ = Cart.objects.get_or_create(user=request.user)
        serializer = CheckoutSerializer(data=request.data, context={"cart": cart, "user": request.user})
        serializer.is_valid(raise_exception=True)
        order = serializer.save()
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)


class MeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response(MeSerializer(request.user).data)

    def patch(self, request):
        serializer = MeSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        # Allow updating customer_profile subfields in one patch.
        cp = request.data.get("customer_profile")
        if cp is not None and hasattr(request.user, "customer_profile"):
            profile = request.user.customer_profile
            if "default_shipping_address" in cp:
                profile.default_shipping_address = cp["default_shipping_address"]
                profile.save(update_fields=["default_shipping_address"])
        serializer.save()
        request.user.refresh_from_db()
        return Response(MeSerializer(request.user).data)


class ApplyForSellerView(APIView):
    """
    POST /api/me/apply-seller/  { "store_name": "Sunny Bazaar" }

    Upgrades a CUSTOMER to SELLER and creates a SellerProfile(is_approved=False).
    An admin still has to approve the store manually before its products go
    live to customers (existing behaviour in ProductViewSet.get_queryset).
    """

    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        store_name = (request.data.get("store_name") or "").strip()
        if not store_name:
            return Response({"detail": "store_name is required."}, status=status.HTTP_400_BAD_REQUEST)
        if len(store_name) > 50:
            return Response({"detail": "store_name is too long."}, status=status.HTTP_400_BAD_REQUEST)

        user = request.user
        if user.role == CustomUser.Role.ADMIN:
            return Response({"detail": "Admins cannot open a store."}, status=status.HTTP_403_FORBIDDEN)

        if SellerProfile.objects.filter(store_name__iexact=store_name).exclude(user=user).exists():
            return Response(
                {"detail": "This store name is already taken."},
                status=status.HTTP_409_CONFLICT,
            )

        if user.role != CustomUser.Role.SELLER:
            user.role = CustomUser.Role.SELLER
            user.save(update_fields=["role"])

        SellerProfile.objects.update_or_create(
            user=user, defaults={"store_name": store_name}
        )
        # Do NOT touch is_approved here - an admin must approve manually.
        user.refresh_from_db()
        return Response(MeSerializer(user).data, status=status.HTTP_200_OK)


class TelegramAuthView(APIView):
    """
    POST { "init_data": "<raw Telegram WebApp initData string>" }
    -> creates/updates the CustomUser tied to that Telegram account and
    returns a JWT access/refresh token pair, mirroring a normal login.
    """

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        init_data = request.data.get("init_data") or ""
        try:
            data = validate_init_data(init_data)
        except TelegramAuthError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_401_UNAUTHORIZED)

        tg_user = data["user"]
        telegram_id = tg_user["id"]

        with transaction.atomic():
            user, created = CustomUser.objects.get_or_create(
                telegram_id=telegram_id,
                defaults={
                    "username": f"tg_{telegram_id}",
                    "first_name": tg_user.get("first_name", "")[:150],
                    "last_name": tg_user.get("last_name", "")[:150],
                    "telegram_username": tg_user.get("username", "")[:64],
                    "telegram_photo_url": tg_user.get("photo_url", ""),
                    "role": CustomUser.Role.CUSTOMER,
                },
            )
            if created:
                user.set_unusable_password()
                user.save(update_fields=["password"])
                CustomerProfile.objects.get_or_create(user=user)
                Cart.objects.get_or_create(user=user)
            else:
                # keep the cached Telegram profile info fresh on every login
                user.telegram_username = tg_user.get("username", "")[:64]
                user.telegram_photo_url = tg_user.get("photo_url", "")
                user.first_name = tg_user.get("first_name", user.first_name)[:150]
                user.last_name = tg_user.get("last_name", user.last_name)[:150]
                user.save(update_fields=["telegram_username", "telegram_photo_url", "first_name", "last_name"])

        refresh = RefreshToken.for_user(user)
        return Response(
            {
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": MeSerializer(user).data,
                "created": created,
            },
            status=status.HTTP_200_OK if not created else status.HTTP_201_CREATED,
        )

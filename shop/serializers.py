from decimal import Decimal
from django.db import transaction
from rest_framework import serializers
from .models import *

class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "slug", "icon"]


class SellerPublicSerializer(serializers.ModelSerializer):
    class Meta:
        model = SellerProfile
        fields = ["id", "store_name", "is_approved"]


class ProductSerializer(serializers.ModelSerializer):
    category_detail = CategorySerializer(source="category", read_only=True)
    seller_detail = SellerPublicSerializer(source="seller", read_only=True)
    in_stock = serializers.BooleanField(read_only=True)
    is_active = serializers.BooleanField(default=True, required=False)

    class Meta:
        model = Product
        fields = ["id", "product_name", "seller", "seller_detail", "price", "description", "category", "category_detail", "image", "stock", "rating", "is_active", "in_stock", "created_at",]
        read_only_fields = ["seller", "rating", "created_at"]

    def validate_price(self, value):
        if value <= 0:
            raise serializers.ValidationError("Price must be greater than zero.")
        return value

    def validate_stock(self, value):
        if value < 0:
            raise serializers.ValidationError("Stock cannot be negative.")
        return value


class CustomerProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomerProfile
        fields = ["default_shipping_address", "favorite_categories"]


class MeSerializer(serializers.ModelSerializer):
    customer_profile = CustomerProfileSerializer(read_only=True)
    seller_profile = SellerPublicSerializer(read_only=True)

    class Meta:
        model = CustomUser
        fields = [
            "id",
            "username",
            "first_name",
            "last_name",
            "role",
            "phone_number",
            "telegram_id",
            "telegram_username",
            "telegram_photo_url",
            "customer_profile",
            "seller_profile",
        ]
        read_only_fields = ["id", "username", "role", "telegram_id", "telegram_username"]


class CartItemSerializer(serializers.ModelSerializer):
    product_detail = ProductSerializer(source="product", read_only=True)
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = CartItem
        fields = ["id", "product", "product_detail", "quantity", "subtotal"]

    def validate(self, attrs):
        product = attrs.get("product") or getattr(self.instance, "product", None)
        quantity = attrs.get("quantity") or getattr(self.instance, "quantity", None)
        if product and quantity and quantity > product.stock:
            raise serializers.ValidationError(
                {"quantity": f"Only {product.stock} unit(s) of '{product.product_name}' left in stock."}
            )
        return attrs


class CartSerializer(serializers.ModelSerializer):
    items = CartItemSerializer(many=True, read_only=True)
    total_price = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    total_items = serializers.IntegerField(read_only=True)

    class Meta:
        model = Cart
        fields = ["id", "items", "total_price", "total_items", "updated_at"]


class OrderItemSerializer(serializers.ModelSerializer):
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = ["id", "product", "product_name", "unit_price", "quantity", "subtotal"]
        read_only_fields = fields


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = ["id", "status", "shipping_address", "total_price", "items", "created_at", "updated_at"]
        read_only_fields = ["status", "total_price", "created_at", "updated_at"]


class CheckoutSerializer(serializers.Serializer):
    """Turns the caller's current cart into an Order, atomically decrementing stock."""

    shipping_address = serializers.CharField(max_length=1000)

    def validate(self, attrs):
        cart: Cart = self.context["cart"]
        if not cart.items.exists():
            raise serializers.ValidationError("Your cart is empty.")

        for item in cart.items.select_related("product"):
            if not item.product.is_active:
                raise serializers.ValidationError(
                    f"'{item.product.product_name}' is no longer available."
                )
            if item.quantity > item.product.stock:
                raise serializers.ValidationError(
                    f"Only {item.product.stock} unit(s) of '{item.product.product_name}' left in stock."
                )
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        cart: Cart = self.context["cart"]
        user = self.context["user"]

        order = Order.objects.create(
            customer=user,
            shipping_address=validated_data["shipping_address"],
        )

        total = Decimal("0.00")
        cart_items = list(cart.items.select_related("product"))
        for item in cart_items:
            product = Product.objects.get(pk=item.product_id)
            if item.quantity > product.stock:
                raise serializers.ValidationError(
                    f"Only {product.stock} unit(s) of '{product.product_name}' left in stock."
                )
            OrderItem.objects.create(
                order=order,
                product=product,
                product_name=product.product_name,
                unit_price=product.price,
                quantity=item.quantity,
            )
            product.stock -= item.quantity
            product.save(update_fields=["stock"])
            total += product.price * item.quantity

        order.total_price = total
        order.save(update_fields=["total_price"])
        cart.items.all().delete()
        return order

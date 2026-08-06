from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Cart, CustomerProfile, CustomUser, SellerProfile


@receiver(post_save, sender=CustomUser)
def create_user_profile(sender, instance, created, **kwargs):
    if not created:
        return

    if instance.role == CustomUser.Role.CUSTOMER:
        CustomerProfile.objects.get_or_create(user=instance)
        Cart.objects.get_or_create(user=instance)
    elif instance.role == CustomUser.Role.SELLER:
        SellerProfile.objects.get_or_create(
            user=instance,
            defaults={"store_name": f"store_{instance.pk}"},
        )

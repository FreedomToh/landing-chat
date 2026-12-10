from enum import StrEnum


class DeliveryState(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"

    def confirm(self):
        return DeliveryState.DELIVERED

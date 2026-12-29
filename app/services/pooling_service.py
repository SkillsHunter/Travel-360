from datetime import timedelta

from app.models.travel_request import TravelRequest

POOLING_WINDOW = timedelta(minutes=30)


def count_pooling_partners(db, request):
    """Count requests that could share a ride with this one: same airport
    and travel date, another company, made at most 30 minutes apart.

    Only compares with the given request, never all requests with each other.
    """

    return (
        db.query(TravelRequest)
        .filter(
            TravelRequest.airport_code == request.airport_code,
            TravelRequest.travel_date == request.travel_date,
            TravelRequest.company_id != request.company_id,
            TravelRequest.request_time.between(
                request.request_time - POOLING_WINDOW,
                request.request_time + POOLING_WINDOW
            )
        )
        .count()
    )

import os
import secrets
import threading
import time
from collections import deque
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.models.travel_request import TravelRequest
from app.services.pooling_service import count_pooling_partners

from app.db.database import get_db

from app.services.deid_service import DeIdentificationService

from app.services.esg_service import (
    get_flight_data,
    green_message
)

router = APIRouter()


# Shared key that every /search call must send in the X-API-Key header.
# Without it /search stays closed, unless TRAVEL360_DEV=1 (local use only).
API_KEY = os.getenv("TRAVEL360_API_KEY")
DEV_MODE = os.getenv("TRAVEL360_DEV") == "1"


def require_api_key(x_api_key: Optional[str] = Header(default=None)):

    if not API_KEY:

        if DEV_MODE:
            return

        raise HTTPException(
            status_code=503,
            detail="Search is closed: TRAVEL360_API_KEY is not set"
        )

    if not (
        x_api_key
        and secrets.compare_digest(x_api_key.encode(), API_KEY.encode())
    ):
        raise HTTPException(status_code=401, detail="Invalid API key")


# One limit for the whole server: all visitors arrive through the Streamlit
# app, so they share its address and a per-IP limit would not separate them.
SEARCHES_PER_MINUTE = int(os.getenv("SEARCHES_PER_MINUTE", "30"))

_recent_searches = deque()
_recent_lock = threading.Lock()


def limit_searches():

    now = time.monotonic()

    with _recent_lock:

        while _recent_searches and now - _recent_searches[0] > 60:
            _recent_searches.popleft()

        if len(_recent_searches) >= SEARCHES_PER_MINUTE:
            raise HTTPException(
                status_code=429,
                detail="Too many searches, please wait a minute"
            )

        _recent_searches.append(now)


class SearchRequest(BaseModel):

    traveler_name: Optional[str] = Field(default=None, max_length=100)

    passport_number: Optional[str] = Field(default=None, max_length=20)

    member_id: Optional[str] = Field(default=None, max_length=40)

    company_id: str = Field(default="COMPANY_A", max_length=40)

    # Format: three-letter origin and destination codes, e.g. DEL-BLR
    route: str = Field(pattern=r"^[A-Z]{3}-[A-Z]{3}$")

    travel_date: date

    @field_validator("route", mode="before")
    @classmethod
    def normalise_route(cls, value):

        if isinstance(value, str):
            return value.strip().upper()

        return value


@router.post(
    "/search",
    dependencies=[Depends(require_api_key), Depends(limit_searches)]
)
def search_travel(
    request: SearchRequest,
    db: Session = Depends(get_db)
):

    payload = request.model_dump(mode="json", exclude_none=True)

    # -----------------------------
    # FLIGHT LOOKUP
    # -----------------------------
    # Comes first, so an unknown route writes nothing to the database.

    route = payload["route"]

    flight = get_flight_data(route)

    if not flight:

        return {
            "error": "No flight found"
        }

    # -----------------------------
    # PRIVACY SANITIZATION
    # -----------------------------

    deid = DeIdentificationService(db)

    sanitized_payload = deid.sanitize(payload)

    # -----------------------------
    # STORE TRAVEL REQUEST
    # -----------------------------

    airport_code = route.split("-")[-1]

    new_request = TravelRequest(
        company_id=payload.get(
            "company_id",
            "COMPANY_A"
        ),

        # Store the token, never the raw name
        traveler_name=sanitized_payload.get(
            "traveler_name"
        ),

        airport_code=airport_code,

        travel_date=payload.get(
            "travel_date"
        ),

        route=route
    )

    db.add(new_request)

    db.commit()

    # -----------------------------
    # EXECUTE POOLING QUERY
    # -----------------------------

    partners = count_pooling_partners(db, new_request)

    pooling_detected = partners > 0

    # The matching travelers plus this one
    total_pooling_travelers = (
        partners + 1 if pooling_detected else 0
    )

    # -----------------------------
    # FINAL RESPONSE
    # -----------------------------

    return {

        "privacy_check": sanitized_payload,

        "flight_result": {

            "flight_number": flight["flight_number"],

            "airline": flight["airline"],

            "route": flight["route"],

            "departure_time": flight["departure_time"],

            "arrival_time": flight["arrival_time"],

            "duration_mins": flight["duration_mins"],

            "price": f"₹{flight['price_inr']}",

            "co2_impact": f"{flight['co2_kg']} kg",

            "esg_rating": flight["esg_rating"],

            "cabin_class": flight["cabin_class"],

            "travel_date": payload.get(
                "travel_date"
            ),

            "esg_message": green_message(
                flight["co2_kg"]
            )
        },

        "pooling": {

            "match_found": pooling_detected,

            "total_matches": total_pooling_travelers,

            "airport_code": airport_code,

            "travel_date": payload.get(
                "travel_date"
            )
        }
    }

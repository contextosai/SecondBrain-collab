"""LOB-specific travel workflows."""

from __future__ import annotations

from brain.travel.ota.models import TravelLob
from brain.travel.ota.workflows import (
    activities,
    buses,
    cabs,
    corporate,
    cruise,
    flights,
    forex,
    hotels,
    insurance,
    packages,
    trains,
    visa,
)

WORKFLOW_DISPATCH = {
    TravelLob.FLIGHTS: flights.run_workflow,
    TravelLob.HOTELS: hotels.run_workflow,
    TravelLob.PACKAGES: packages.run_workflow,
    TravelLob.TRAINS: trains.run_workflow,
    TravelLob.BUSES: buses.run_workflow,
    TravelLob.CABS: cabs.run_workflow,
    TravelLob.ACTIVITIES: activities.run_workflow,
    TravelLob.VISA: visa.run_workflow,
    TravelLob.CRUISE: cruise.run_workflow,
    TravelLob.FOREX: forex.run_workflow,
    TravelLob.INSURANCE: insurance.run_workflow,
    TravelLob.CORPORATE: corporate.run_workflow,
}

__all__ = ["WORKFLOW_DISPATCH"]

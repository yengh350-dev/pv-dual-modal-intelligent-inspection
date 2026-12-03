"""Apply the station membership of the parent mission to inspection evidence."""
from sqlalchemy import select, true

from .models import EnergyMember, EnergyStation, Mission


def visible_mission(column, user):
    if user.role == "admin":
        return true()
    allowed = (select(Mission.id).select_from(Mission)
               .join(EnergyStation, Mission.site == EnergyStation.name)
               .join(EnergyMember, EnergyMember.station_id == EnergyStation.id)
               .where(EnergyMember.user_id == user.id).correlate(None))
    return column.in_(allowed)

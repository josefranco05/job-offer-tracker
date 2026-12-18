"""Pydantic schemas shared by every component. They import nothing but Pydantic."""

from schemas.offer import Eligibility, Offer, Salary

__all__ = ["Eligibility", "Offer", "Salary"]

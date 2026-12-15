from datetime import datetime
from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    mobile = db.Column(db.String(20), unique=True, nullable=False, index=True)
    address = db.Column(db.String(255), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="customer")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    bookings = db.relationship(
        "Booking",
        foreign_keys="Booking.user_id",
        back_populates="customer",
        lazy=True,
        cascade="all, delete-orphan",
    )
    assigned_rides = db.relationship(
        "Booking",
        foreign_keys="Booking.driver_id",
        back_populates="driver",
        lazy=True,
    )
    driver_profile = db.relationship(
        "DriverProfile",
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
    )
    ride_dispatches = db.relationship(
        "BookingDispatch",
        back_populates="driver",
        lazy=True,
        cascade="all, delete-orphan",
    )

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def is_driver(self) -> bool:
        return self.role == "driver"

    @property
    def is_customer(self) -> bool:
        return self.role == "customer"

    def __repr__(self) -> str:
        return f"<User {self.email} ({self.role})>"


class DriverProfile(db.Model):
    __tablename__ = "driver_profiles"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False, index=True
    )
    license_number = db.Column(db.String(60), nullable=False)
    vehicle_name = db.Column(db.String(120), nullable=False)
    vehicle_category = db.Column(db.String(50), nullable=False, index=True)
    vehicle_plate = db.Column(db.String(40), nullable=False)
    passenger_capacity = db.Column(db.Integer, nullable=False, default=4)
    transmission = db.Column(db.String(40), nullable=False, default="Manual")
    fuel_type = db.Column(db.String(40), nullable=False, default="Petrol")
    service_province = db.Column(db.String(120), nullable=True)
    service_district = db.Column(db.String(120), nullable=True)
    service_local_level = db.Column(db.String(180), nullable=True)
    service_area = db.Column(db.String(255), nullable=True)
    serves_all_nepal = db.Column(db.Boolean, nullable=False, default=False)
    is_online = db.Column(db.Boolean, nullable=False, default=False)
    approval_status = db.Column(
        db.String(20), nullable=False, default="Pending", index=True
    )
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    user = db.relationship("User", back_populates="driver_profile")

    @property
    def service_location_display(self) -> str:
        if self.serves_all_nepal:
            return "All Nepal"
        parts = [
            p
            for p in (
                self.service_area,
                self.service_local_level,
                self.service_district,
                self.service_province,
            )
            if p
        ]
        return ", ".join(parts) if parts else "Not specified"

    def __repr__(self) -> str:
        return f"<DriverProfile user={self.user_id} {self.vehicle_category} ({self.approval_status})>"


class Vehicle(db.Model):
    __tablename__ = "vehicles"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(50), nullable=False, index=True)
    passenger_capacity = db.Column(db.Integer, nullable=False)
    price_per_day = db.Column(db.Float, nullable=False)
    transmission = db.Column(db.String(40), nullable=False)
    fuel_type = db.Column(db.String(40), nullable=False)
    plate_number = db.Column(db.String(40), unique=True, nullable=False)
    description = db.Column(db.Text, nullable=False)
    image_filename = db.Column(
        db.String(255), nullable=False, default="car_sedan.jpg"
    )
    location_province = db.Column(db.String(120), nullable=True)
    location_district = db.Column(db.String(120), nullable=True)
    location_local_level = db.Column(db.String(180), nullable=True)
    location_ward = db.Column(db.Integer, nullable=True)
    serves_all_nepal = db.Column(db.Boolean, nullable=False, default=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    bookings = db.relationship(
        "Booking",
        back_populates="vehicle",
        lazy=True,
    )

    def __repr__(self) -> str:
        return f"<Vehicle {self.name} ({self.plate_number})>"


class Booking(db.Model):
    __tablename__ = "bookings"

    id = db.Column(db.Integer, primary_key=True)
    booking_reference = db.Column(
        db.String(40), unique=True, nullable=False, index=True
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    vehicle_id = db.Column(
        db.Integer, db.ForeignKey("vehicles.id"), nullable=False, index=True
    )
    driver_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True, index=True
    )
    pickup_location = db.Column(db.String(400), nullable=False)
    destination = db.Column(db.String(400), nullable=False)
    pickup_province = db.Column(db.String(120), nullable=True)
    pickup_district = db.Column(db.String(120), nullable=True)
    pickup_local_level = db.Column(db.String(180), nullable=True)
    pickup_ward = db.Column(db.Integer, nullable=True)
    pickup_tole = db.Column(db.String(200), nullable=True)
    destination_province = db.Column(db.String(120), nullable=True)
    destination_district = db.Column(db.String(120), nullable=True)
    destination_local_level = db.Column(db.String(180), nullable=True)
    destination_ward = db.Column(db.Integer, nullable=True)
    destination_tole = db.Column(db.String(200), nullable=True)
    pickup_lat = db.Column(db.Float, nullable=True)
    pickup_lng = db.Column(db.Float, nullable=True)
    destination_lat = db.Column(db.Float, nullable=True)
    destination_lng = db.Column(db.Float, nullable=True)
    pickup_date = db.Column(db.Date, nullable=False)
    return_date = db.Column(db.Date, nullable=False)
    pickup_time = db.Column(db.String(20), nullable=True)
    passenger_count = db.Column(db.Integer, nullable=True)
    rental_days = db.Column(db.Integer, nullable=False)
    total_price = db.Column(db.Float, nullable=False)
    notes = db.Column(db.Text, nullable=True)
    status = db.Column(
        db.String(30), nullable=False, default="Pending", index=True
    )
    driver_assigned_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    customer = db.relationship(
        "User", foreign_keys=[user_id], back_populates="bookings"
    )
    driver = db.relationship(
        "User", foreign_keys=[driver_id], back_populates="assigned_rides"
    )
    vehicle = db.relationship("Vehicle", back_populates="bookings")
    dispatches = db.relationship(
        "BookingDispatch",
        back_populates="booking",
        lazy=True,
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Booking {self.booking_reference} ({self.status})>"


class BookingDispatch(db.Model):
    __tablename__ = "booking_dispatches"
    __table_args__ = (
        db.UniqueConstraint("booking_id", "driver_id", name="uq_booking_driver_dispatch"),
    )

    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(
        db.Integer, db.ForeignKey("bookings.id"), nullable=False, index=True
    )
    driver_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    status = db.Column(db.String(20), nullable=False, default="Pending", index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    responded_at = db.Column(db.DateTime, nullable=True)

    booking = db.relationship("Booking", back_populates="dispatches")
    driver = db.relationship("User", back_populates="ride_dispatches")

    def __repr__(self) -> str:
        return f"<BookingDispatch booking={self.booking_id} driver={self.driver_id} ({self.status})>"

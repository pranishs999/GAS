from models import User, Vehicle, db

DEMO_ADMIN_EMAIL = "admin@garmautosewa.edu.np"
DEMO_ADMIN_MOBILE = "9800000001"
DEMO_ADMIN_PASSWORD = "AdminDemo@2025"

SAMPLE_VEHICLES = [
    {
        "name": "Swift Dzire Comfort Sedan",
        "category": "Cars",
        "passenger_capacity": 4,
        "price_per_day": 4500.0,
        "transmission": "Manual",
        "fuel_type": "Petrol",
        "plate_number": "BA 1 CHA 4821",
        "description": (
            "Smooth, fuel-efficient 4-passenger highway sedan ideal for family "
            "visits, airport pickups, and district headquarters travel."
        ),
        "image_filename": "car_sedan.jpg",
        "location_province": "Bagmati Pradesh",
        "location_district": "Kathmandu",
        "location_local_level": "Kathmandu Metropolitan City",
        "location_ward": 28,
        "serves_all_nepal": True,
        "is_active": True,
    },
    {
        "name": "Hyundai i20 City Hatchback",
        "category": "Cars",
        "passenger_capacity": 4,
        "price_per_day": 3800.0,
        "transmission": "Manual",
        "fuel_type": "Petrol",
        "plate_number": "BA 2 KHA 1940",
        "description": (
            "Nimble compact hatchback designed for narrow town roads, quick "
            "errands, and comfortable short-to-medium intercity trips."
        ),
        "image_filename": "car_hatchback.jpg",
        "location_province": "Bagmati Pradesh",
        "location_district": "Lalitpur",
        "location_local_level": "Lalitpur Metropolitan City",
        "location_ward": 3,
        "serves_all_nepal": False,
        "is_active": True,
    },
    {
        "name": "Mahindra Scorpio 4x4 S11",
        "category": "SUVs",
        "passenger_capacity": 7,
        "price_per_day": 8500.0,
        "transmission": "4WD Manual",
        "fuel_type": "Diesel",
        "plate_number": "BA 3 CHA 7712",
        "description": (
            "High-clearance 7-seater mountain SUV built for steep hill highways, "
            "monsoon road conditions, and long regional family tours."
        ),
        "image_filename": "suv_scorpio.jpg",
        "location_province": "Bagmati Pradesh",
        "location_district": "Kathmandu",
        "location_local_level": "Kathmandu Metropolitan City",
        "location_ward": 16,
        "serves_all_nepal": True,
        "is_active": True,
    },
    {
        "name": "Tata Nexon EV Prime",
        "category": "SUVs",
        "passenger_capacity": 5,
        "price_per_day": 6200.0,
        "transmission": "Automatic",
        "fuel_type": "Electric",
        "plate_number": "BA 4 CHA 3309",
        "description": (
            "Quiet, zero-emission electric compact SUV with automatic drive and "
            "generous cabin space for eco-conscious valley journeys."
        ),
        "image_filename": "suv_electric.svg",
        "location_province": "Bagmati Pradesh",
        "location_district": "Kathmandu",
        "location_local_level": "Kathmandu Metropolitan City",
        "location_ward": 10,
        "serves_all_nepal": False,
        "is_active": True,
    },
    {
        "name": "Mahindra Bolero Hill Jeep",
        "category": "Jeeps",
        "passenger_capacity": 8,
        "price_per_day": 7200.0,
        "transmission": "4WD Manual",
        "fuel_type": "Diesel",
        "plate_number": "GA 1 JA 6514",
        "description": (
            "Rugged 4x4 rural utility jeep trusted across gravel trails, village "
            "feeder roads, and high-altitude community transport routes."
        ),
        "image_filename": "jeep_bolero.jpg",
        "location_province": "Gandaki Pradesh",
        "location_district": "Kaski",
        "location_local_level": "Pokhara Metropolitan City",
        "location_ward": 6,
        "serves_all_nepal": False,
        "is_active": True,
    },
    {
        "name": "Toyota HiAce High-Roof Van",
        "category": "Vans",
        "passenger_capacity": 14,
        "price_per_day": 11500.0,
        "transmission": "Manual",
        "fuel_type": "Diesel",
        "plate_number": "BA 1 PA 8823",
        "description": (
            "Spacious 14-seater air-conditioned commuter van suited for school "
            "field trips, wedding parties, and group highway charters."
        ),
        "image_filename": "van_hiace.jpg",
        "location_province": "Bagmati Pradesh",
        "location_district": "Kathmandu",
        "location_local_level": "Kathmandu Metropolitan City",
        "location_ward": 26,
        "serves_all_nepal": True,
        "is_active": True,
    },
    {
        "name": "Force Traveller Village Tourer",
        "category": "Vans",
        "passenger_capacity": 12,
        "price_per_day": 9800.0,
        "transmission": "Manual",
        "fuel_type": "Diesel",
        "plate_number": "BA 2 PA 5192",
        "description": (
            "Dependable 12-passenger tourer van featuring wide entry steps, "
            "comfortable bench seating, and generous luggage rack capacity."
        ),
        "image_filename": "van_tourer.svg",
        "location_province": "Bagmati Pradesh",
        "location_district": "Chitwan",
        "location_local_level": "Bharatpur Metropolitan City",
        "location_ward": 10,
        "serves_all_nepal": False,
        "is_active": True,
    },
    {
        "name": "Ashok Leyland Deluxe Coach",
        "category": "Buses",
        "passenger_capacity": 35,
        "price_per_day": 18500.0,
        "transmission": "Manual",
        "fuel_type": "Diesel",
        "plate_number": "BA 1 KHA 9044",
        "description": (
            "Full-size 35-seat excursion coach tailored for college tours, "
            "community events, and long-distance group travel across Nepal."
        ),
        "image_filename": "bus_deluxe.jpg",
        "location_province": "Bagmati Pradesh",
        "location_district": "Kathmandu",
        "location_local_level": "Kathmandu Metropolitan City",
        "location_ward": 28,
        "serves_all_nepal": True,
        "is_active": True,
    },
    {
        "name": "Passenger Auto Rickshaw",
        "category": "Auto Rickshaw",
        "passenger_capacity": 3,
        "price_per_day": 1500.0,
        "transmission": "Manual",
        "fuel_type": "Petrol",
        "plate_number": "LU 1 HA 2418",
        "description": (
            "Traditional three-wheeled Nepali passenger auto rickshaw ideal for "
            "local bazaar errands, neighborhood commutes, and affordable village-to-town rides."
        ),
        "image_filename": "auto_rickshaw.jpg",
        "location_province": "Lumbini Pradesh",
        "location_district": "Rupandehi",
        "location_local_level": "Butwal Sub-Metropolitan City",
        "location_ward": 4,
        "serves_all_nepal": False,
        "is_active": True,
    },
]


def seed_database() -> None:
    """Populate initial demo admin and sample vehicles idempotently."""
    admin = User.query.filter_by(role="admin").first()
    if not admin:
        admin = User(
            full_name="System Administrator",
            email=DEMO_ADMIN_EMAIL,
            mobile=DEMO_ADMIN_MOBILE,
            address="Garm Auto Sewa Central Office, Kathmandu",
            role="admin",
        )
        admin.set_password(DEMO_ADMIN_PASSWORD)
        db.session.add(admin)

    existing_plates = {v.plate_number for v in Vehicle.query.all()}
    for item in SAMPLE_VEHICLES:
        if item["plate_number"] not in existing_plates:
            db.session.add(Vehicle(**item))

    db.session.commit()


if __name__ == "__main__":
    from app import create_app

    app = create_app(auto_seed=False)
    with app.app_context():
        db.create_all()
        seed_database()
        print(
            f"Seed complete: {User.query.filter_by(role='admin').count()} admin(s), "
            f"{Vehicle.query.count()} vehicle(s)."
        )

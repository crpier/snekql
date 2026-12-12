CREATE TABLE shipments (
    tenant TEXT NOT NULL,
    shipment_id INTEGER NOT NULL,
    PRIMARY KEY (tenant, shipment_id DESC)
) STRICT;

CREATE TABLE dispatch_instructions (
    tenant TEXT NOT NULL,
    shipment_id INTEGER NOT NULL,
    handling_tags TEXT,
    PRIMARY KEY (tenant, shipment_id),
    FOREIGN KEY (tenant, shipment_id) REFERENCES shipments (tenant, shipment_id)
) STRICT;

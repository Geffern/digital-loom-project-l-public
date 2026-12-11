-- Additional fictional residents for the 30-person demonstration.
-- This transaction-local fixture is shared by new setup and explicit expansion.
-- One of each six scenarios is added per group; original R001-R006 stay intact.
CREATE TEMP TABLE _project_l_demo_expansion ON COMMIT DROP AS
SELECT
    'R' || lpad(number::text, 3, '0') AS resident_id,
    full_name,
    date_of_birth,
    (number * 101)::text || ' Demo ' || street || ', Exampleville, MA 00000' AS mailing_address,
    email,
    'LIC' || (1000 + number)::text AS license_id,
    'DEMO-MA-' || (1000 + number)::text AS license_number,
    'D'::text AS license_class,
    CASE WHEN (number - 1) % 6 = 5 THEN 'suspended' ELSE 'active' END AS status,
    CASE (number - 1) % 6
        WHEN 0 THEN '2026-11-05'
        WHEN 1 THEN '2026-09-15'
        WHEN 2 THEN '2026-11-20'
        WHEN 3 THEN '2028-01-10'
        WHEN 4 THEN '2026-12-01'
        ELSE '2026-11-30'
    END AS expires_on,
    CASE WHEN (number - 1) % 6 = 4 THEN 'in_person' ELSE 'online' END AS renewal_channel,
    CASE WHEN (number - 1) % 6 = 2 THEN 'HOLD' || (1000 + number)::text ELSE NULL END AS hold_id
FROM (VALUES
    (7, 'Nadia Hassan', '1990-06-14', 'Aspen Lane', 'nadia.hassan@example.test'),
    (8, 'Luis Moreno', '1978-12-03', 'Spruce Street', 'luis.moreno@example.test'),
    (9, 'Priya Shah', '1996-09-21', 'Magnolia Road', 'priya.shah@example.test'),
    (10, 'Marcus Brooks', '1985-01-30', 'Dogwood Avenue', 'marcus.brooks@example.test'),
    (11, 'Sofia Almeida', '1992-02-29', 'Hickory Court', 'sofia.almeida@example.test'),
    (12, 'Daniel Kim', '1969-07-08', 'Sycamore Place', 'daniel.kim@example.test'),
    (13, 'Amara Okafor', '1994-03-17', 'Chestnut Lane', 'amara.okafor@example.test'),
    (14, 'Ethan Walsh', '1981-11-04', 'Juniper Street', 'ethan.walsh@example.test'),
    (15, 'Mei Lin', '2000-05-26', 'Poplar Road', 'mei.lin@example.test'),
    (16, 'Gabriel Santos', '1988-10-11', 'Cypress Avenue', 'gabriel.santos@example.test'),
    (17, 'Aisha Rahman', '1975-04-19', 'Redwood Court', 'aisha.rahman@example.test'),
    (18, 'Owen Sullivan', '1998-08-02', 'Alder Place', 'owen.sullivan@example.test'),
    (19, 'Isabel Flores', '1984-12-15', 'Beech Lane', 'isabel.flores@example.test'),
    (20, 'Noah Campbell', '1991-06-07', 'Laurel Street', 'noah.campbell@example.test'),
    (21, 'Leila Haddad', '1972-09-28', 'Linden Road', 'leila.haddad@example.test'),
    (22, 'Mateo Cruz', '1997-01-13', 'Walnut Avenue', 'mateo.cruz@example.test'),
    (23, 'Zoe Robinson', '1986-07-24', 'Pine Court', 'zoe.robinson@example.test'),
    (24, 'Arjun Mehta', '1993-11-09', 'Fir Place', 'arjun.mehta@example.test'),
    (25, 'Camila Torres', '1980-02-18', 'Pear Lane', 'camila.torres@example.test'),
    (26, 'Henry Wu', '2001-10-05', 'Plum Street', 'henry.wu@example.test'),
    (27, 'Fatima Yusuf', '1989-05-31', 'Olive Road', 'fatima.yusuf@example.test'),
    (28, 'Luca Rossi', '1968-03-22', 'Palm Avenue', 'luca.rossi@example.test'),
    (29, 'Anika Das', '1995-08-16', 'Cherry Court', 'anika.das@example.test'),
    (30, 'Caleb Johnson', '1982-04-06', 'Hawthorn Place', 'caleb.johnson@example.test')
) AS fixtures(number, full_name, date_of_birth, street, email);

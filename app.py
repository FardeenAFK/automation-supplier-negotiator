"""Open this automation on a local screen:  python3 app.py"""
from ui import serve

serve('Supplier negotiator', 'Negotiates the small supplier contracts nobody has time for, inside limits you set, and hands the hard ones to a person.', ['Read suppliers and your limits', 'Negotiate round by round', 'Report deals and hand-overs'])

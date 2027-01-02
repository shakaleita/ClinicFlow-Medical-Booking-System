import os,sys,tempfile
from pathlib import Path
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
os.environ['APP_DB']=str(Path(tempfile.mkdtemp(prefix='regression-'))/'test.db')
os.environ['OWNER_SETUP_TOKEN']='test-only-setup-token-1234567890123'
# Import a private copy of the app, then put back whatever other test modules loaded.
_previous=sys.modules.pop('main',None)
import main
if _previous is not None:
    sys.modules['main']=_previous
OWNER={'username':'qaowner','password':'DemoPassword123!'}
client=TestClient(main.app)
assert client.post('/api/auth/register',json={**OWNER,'setup_token':os.environ['OWNER_SETUP_TOKEN']}).status_code==201
assert client.post('/api/auth/login',json=OWNER).status_code==200

def book(doctor,time='10:00',patient='Synthetic Patient'):
    return client.post('/api/items',json={'patient':patient,'doctor':doctor,'day':'2027-03-01','time':time})

def test_spacing_and_capitals_do_not_allow_a_double_booking():
    assert book('Dr Rivera').status_code==201
    for variant in ('Dr Rivera ','  Dr  Rivera','dr rivera'):
        assert book(variant).status_code==409,variant

def test_availability_uses_the_same_doctor_identity():
    assert book('Dr Okafor','11:00').status_code==201
    found=client.get('/api/availability',params={'doctor':' dr  okafor ','day':'2027-03-01'}).json()
    assert found['booked_times']==['11:00']

def test_blank_names_are_rejected():
    assert book('   ','12:00').status_code==422
    assert book('Dr Rivera','12:00',patient='   ').status_code==422

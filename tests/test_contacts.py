

def test_contacts_without_a_name_are_left_out():
    import json
    from fastcu import contacts as CT
    raw = json.dumps([{"id": "1", "name": "4162sab4162@gmail.com", "emails": ["4162sab4162@gmail.com"]},
                      {"id": "2", "name": "(603) 233-3588", "phones": ["(603) 233-3588"]},
                      {"id": "3", "name": "Room 101", "phones": ["555 0101"]},
                      {"id": "4", "name": "Sam Lee", "phones": ["555 0123"]}])
    assert [r["name"] for r in CT.parse(raw)] == ["Room 101", "Sam Lee"]

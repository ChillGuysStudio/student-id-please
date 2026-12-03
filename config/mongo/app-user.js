// The first member runs this once, when it initializes an empty data directory. The other members copy the user
// when they join. The service connects as this user, which can read and write only the service's database.
const database = process.env.APP_DB;
db.getSiblingDB(database).createUser({
  user: process.env.APP_USER,
  pwd: process.env.APP_PASSWORD,
  roles: [{role: "readWrite", db: database}],
});

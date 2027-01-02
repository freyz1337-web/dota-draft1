import collect,kills_model as k,json
r=k.run(collect.get);print(r and r["matches"]);R=k.load();print("без полей",sum(len(x)<14 for x in R.values()),"последний",max(x[1] for x in R.values()),len(json.load(open("docs/win.json"))["players"]))

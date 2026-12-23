$hed=<>;
while(<>){
	s/\s+$//;
	@fld=split(/,/,$_);
	print("$fld[1]\n");
}
